"""VNext.14: Change-Impact Regression Selection, Controlled Patch Approval & Release Governance tests."""

from __future__ import annotations

import pytest
import yaml

from app.core.exceptions import APIException
from app.qa_agent import orchestrator_service
from app.qa_agent.change_impact import analyze_change_impact
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.primitives import PackV2ScenarioExecutor
from app.qa_agent.release_governance import (
    ReleasePolicy,
    apply_patch_review_decision,
    evaluate_release_readiness,
    export_approved_ui_map_patch_bundle,
    extract_patch_records_from_report,
)
from app.qa_agent.runtime_heal import attempt_runtime_self_heal


def test_change_impact_ranks_pack_v2_scenarios_and_flags_uncovered_critical_gaps():
    pack = discover_packs()["demo-webapp"]

    # 1. Support/offline change maps cleanly to Pack v2 multi-actor-isolation-demo
    impact = analyze_change_impact(
        pack,
        changed_files=[
            "src/pages/support/ChatPane.tsx",
            "src/hooks/useOfflineReconnect.ts",
        ],
        change_summary="修复客服会话账号切换隔离与单页断网重连提示",
    )
    assert impact.change_risk_tier == "HIGH"
    assert impact.recommended_scenarios
    assert impact.recommended_scenarios[0].target_ref == "multi-actor-isolation-demo"
    assert "src/pages/support/ChatPane.tsx" in impact.recommended_scenarios[0].matched_files
    assert impact.suggested_nl_instruction
    assert len(impact.impact_proof) == 64

    # 2. Benign file name containing 'pay' substring (payload) MUST NOT falsely escalate to CRITICAL
    benign = analyze_change_impact(
        pack,
        changed_files=["src/utils/payload_parser.ts"],
        change_summary="Refactor JSON payload helper",
    )
    assert benign.change_risk_tier != "CRITICAL"

    # 3. Real payment/refund path escalates to CRITICAL and flags uncovered coverage gap
    critical = analyze_change_impact(
        pack,
        changed_files=["src/services/payment/refund_handler.py"],
        change_summary="Update refund settlement logic",
    )
    assert critical.change_risk_tier == "CRITICAL"
    assert any("UNCOVERED_CRITICAL_RISK" in u for u in critical.uncovered_risk_areas)

    # 4. Empty input fails closed
    with pytest.raises(ValueError, match="At least one"):
        analyze_change_impact(pack)


def test_controlled_patch_approval_workflow_and_grouped_yaml_export():
    report = {
        "session_id": "orch-heal-1",
        "pack_slug": "demo-webapp",
        "environment": "test",
        "resilience": {
            "self_heal_events": [
                {
                    "proposal_id": "heal-aaa111",
                    "page_ref": "support",
                    "control_ref": "send_btn",
                    "old_selector": ".old-send",
                    "new_selector": '[data-testid="send-message"]',
                    "source": "dom_semantic_match",
                    "confidence": 0.91,
                },
                {
                    "proposal_id": "heal-bbb222",
                    "page_ref": "support",
                    "control_ref": "composer",
                    "old_selector": ".old-input",
                    "new_selector": '[data-testid="message-input"]',
                    "source": "pack_fallback",
                    "confidence": 0.92,
                },
            ],
            "flaky_events": [],
        },
    }

    records = extract_patch_records_from_report(report)
    assert len(records) == 2
    assert all(r.status == "PENDING_REVIEW" and r.auto_mutated_disk is False for r in records)

    # Reviewer must be non-empty
    with pytest.raises(ValueError, match="reviewer"):
        apply_patch_review_decision(records[0], decision="APPROVED", reviewer="  ")

    approved_0 = apply_patch_review_decision(records[0], decision="APPROVED", reviewer="qa.lead", note="LGTM")
    approved_1 = apply_patch_review_decision(records[1], decision="APPROVED", reviewer="qa.lead", note="verified")
    assert approved_0.status == "APPROVED" and approved_0.auto_mutated_disk is False
    assert len(approved_0.audit_history) == 2

    # Conflicting re-decision must fail closed
    with pytest.raises(ValueError, match="conflicting transition"):
        apply_patch_review_decision(approved_0, decision="REJECTED", reviewer="qa.other")

    # Exported YAML bundle groups controls cleanly under the same page_ref and parses via yaml.safe_load
    bundle = export_approved_ui_map_patch_bundle("demo-webapp", [approved_0, approved_1])
    assert bundle["approved_count"] == 2
    assert bundle["auto_mutated_disk"] is False
    assert len(bundle["bundle_proof"]) == 64
    parsed = yaml.safe_load(bundle["yaml_snippet"])
    assert set(parsed["pages"]["support"]["controls"].keys()) == {"send_btn", "composer"}


def test_release_governance_trends_strict_self_heal_and_uncovered_critical_gate():
    pack = discover_packs()["demo-webapp"]

    run1 = {
        "session_id": "orch-run-1",
        "pack_slug": "demo-webapp",
        "environment": "test",
        "summary": {"total_sub_goals": 2, "passed": 1, "failed": 1, "blocked": 0},
        "findings": [{"target_ref": "s1", "outcome": "FAIL", "reason": "broken media on QA5-1111"}],
        "resilience": {"self_heal_events": [], "flaky_events": []},
        "sub_goal_results": [{"teardown_verified": True}, {"teardown_verified": True}],
    }
    run2 = {
        "session_id": "orch-run-2",
        "pack_slug": "demo-webapp",
        "environment": "test",
        "summary": {"total_sub_goals": 2, "passed": 2, "failed": 0, "blocked": 0},
        "findings": [],
        "resilience": {
            "self_heal_events": [
                {
                    "proposal_id": "heal-p1",
                    "page_ref": "support",
                    "control_ref": "send_btn",
                    "old_selector": ".stale-send",
                    "new_selector": '[data-testid="send-btn"]',
                    "confidence": 0.90,
                }
            ],
            "flaky_events": [{"step_id": "S1", "classification": "FLAKY"}],
        },
        "sub_goal_results": [{"teardown_verified": True}, {"teardown_verified": True}],
    }

    # 1. Strict self-heal blocks GO while proposal is PENDING_REVIEW; resolved defect tracked cleanly
    d_strict = evaluate_release_readiness(
        run2,
        historical_reports=[run1],
        policy=ReleasePolicy(strict_self_heal=True, max_flaky_rate=0.20),
    )
    assert d_strict.release_verdict == "NEEDS_INFO"
    assert "PENDING_SELF_HEAL_REVIEW:1" in d_strict.blocking_gates
    assert d_strict.trend.history_runs_compared == 1
    assert d_strict.trend.pass_rate_delta == 0.5
    assert len(d_strict.trend.resolved_defect_fingerprints) == 1
    assert d_strict.trend.flaky_trend == "DEGRADING"
    assert "FLAKY_RATE_ELEVATED" in " ".join(d_strict.advisories)

    # 2. Approving proposal unblocks GO under strict_self_heal
    rec = extract_patch_records_from_report(run2)[0]
    rec_ok = apply_patch_review_decision(rec, decision="APPROVED", reviewer="qa.lead")
    d_go = evaluate_release_readiness(
        run2,
        historical_reports=[run1],
        patch_reviews=[rec_ok],
        policy=ReleasePolicy(strict_self_heal=True),
    )
    assert d_go.release_verdict == "GO"
    assert "Senior QA Release Decision: `GO`" in d_go.markdown_summary
    assert len(d_go.decision_proof) == 64

    # 3. Rejecting proposal escalates to hard NO_GO
    rec_bad = apply_patch_review_decision(rec, decision="REJECTED", reviewer="qa.lead", note="false target")
    d_nogo = evaluate_release_readiness(run2, historical_reports=[run1], patch_reviews=[rec_bad])
    assert d_nogo.release_verdict == "NO_GO"
    assert "SELF_HEAL_PROPOSAL_REJECTED:1" in d_nogo.blocking_gates

    # 4. Uncovered CRITICAL change impact blocks GO -> NEEDS_INFO
    crit_impact = analyze_change_impact(
        pack,
        changed_files=["src/services/payment/withdraw.py"],
        change_summary="Update withdraw payout limit",
    )
    d_crit = evaluate_release_readiness(
        run2,
        historical_reports=[run1],
        patch_reviews=[rec_ok],
        change_impact=crit_impact,
    )
    assert d_crit.release_verdict == "NEEDS_INFO"
    assert any(g.startswith("UNCOVERED_CRITICAL_CHANGE_RISK:") for g in d_crit.blocking_gates)


def test_orchestrator_service_governance_project_isolation_and_api_wiring():
    orchestrator_service.clear_sessions()

    # 1. Change impact service call
    imp = orchestrator_service.analyze_pack_change_impact(
        project_id=7,
        pack_slug="demo-webapp",
        changed_files=["src/pages/support/ChatPane.tsx"],
        change_summary="客服隔离回归",
    )
    assert imp["pack_slug"] == "demo-webapp"
    assert imp["recommended_scenarios"][0]["target_ref"] == "multi-actor-isolation-demo"

    # 2. Execute session that triggers a self-heal proposal -> auto-registered in project 7
    plan = orchestrator_service.create_plan(
        project_id=7,
        pack_slug="demo-webapp",
        instruction="执行账号隔离与单页断网",
        client_targets=["desktop_chromium"],
        clarifications={"confirm_stateful_scope": "confirm_execute"},
    )
    sid = plan["session_id"]

    # Before execution -> 409 RELEASE_DECISION_NOT_READY
    with pytest.raises(APIException) as exc_pre:
        orchestrator_service.get_release_decision(project_id=7, session_id=sid)
    assert exc_pre.value.http_status == 409

    async def healing_nav(_ctx):
        heal = attempt_runtime_self_heal(
            ".stale-nav",
            "Open support panel",
            [{"tag": "button", "data_testid": "support-panel", "text": "Support Panel"}],
            page_ref="support",
            control_ref="open_btn",
        )
        return {
            "outcome": "PASS",
            "evidence": {"self_heal": heal.proposal.model_dump(mode="json") if heal.proposal else None},
        }

    async def ok_step(_ctx):
        return {"outcome": "PASS"}

    executor = PackV2ScenarioExecutor(
        {
            "navigate": healing_nav,
            "fault_inject": ok_step,
            "audit_isolation": ok_step,
            "verify_teardown": ok_step,
        }
    )
    orchestrator_service.run_frozen_session(
        project_id=7,
        session_id=sid,
        plan_digest=plan["plan_digest"],
        human_confirmed=True,
        scenario_executor=executor,
    )

    listed = orchestrator_service.list_heal_proposals(project_id=7, pack_slug="demo-webapp")
    assert listed["total"] == 1
    pid = listed["items"][0]["proposal_id"]

    # Cross-project isolation: project 8 MUST NOT see or review project 7's proposals or release decision
    assert orchestrator_service.list_heal_proposals(project_id=8, pack_slug="demo-webapp")["total"] == 0
    with pytest.raises(APIException) as exc_other_rev:
        orchestrator_service.review_heal_proposal(
            project_id=8, proposal_id=pid, decision="APPROVED", reviewer="intruder"
        )
    assert exc_other_rev.value.http_status == 404
    with pytest.raises(APIException) as exc_other_dec:
        orchestrator_service.get_release_decision(project_id=8, session_id=sid)
    assert exc_other_dec.value.http_status == 404

    # Strict release decision before approval -> NEEDS_INFO
    dec_before = orchestrator_service.get_release_decision(project_id=7, session_id=sid, strict_self_heal=True)
    assert dec_before["release_verdict"] == "NEEDS_INFO"

    # Approve proposal -> strict release decision becomes GO and patch bundle exports 1 approved patch
    reviewed = orchestrator_service.review_heal_proposal(
        project_id=7, proposal_id=pid, decision="APPROVED", reviewer="qa.lead", note="confirmed"
    )
    assert reviewed["status"] == "APPROVED" and reviewed["auto_mutated_disk"] is False

    dec_after = orchestrator_service.get_release_decision(project_id=7, session_id=sid, strict_self_heal=True)
    assert dec_after["release_verdict"] == "GO"

    listed_after = orchestrator_service.list_heal_proposals(project_id=7, pack_slug="demo-webapp")
    assert listed_after["approved_patch_bundle"]["approved_count"] == 1

    # Verify FastAPI OpenAPI mounts all 4 new VNext.14 routes cleanly
    from app.main import app as fastapi_app

    paths = set(fastapi_app.openapi()["paths"].keys())
    assert "/api/v1/qa-agent/orchestrate/impact-analysis" in paths
    assert "/api/v1/qa-agent/orchestrate/heal-proposals" in paths
    assert "/api/v1/qa-agent/orchestrate/heal-proposals/{proposal_id}/review" in paths
    assert "/api/v1/qa-agent/orchestrate/{session_id}/release-decision" in paths
