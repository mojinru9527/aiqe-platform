"""VNext.12: Unified NL Senior QA Orchestrator, Interactive Clarification, L1 Mutation + Teardown, & API tests."""

from __future__ import annotations

import asyncio

import pytest

from app.core.exceptions import APIException
from app.qa_agent import orchestrator_service
from app.qa_agent.orchestrator import (
    SubGoalSpec,
    apply_clarifications,
    execute_frozen_plan,
    understand_and_plan,
)
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.primitives import PackV2ScenarioExecutor
from app.qa_agent.react_tools import (
    ReActPrimitiveBridge,
    execute_controlled_l1_mutation,
    run_subgoal_budgeted_loop,
)


def test_nl_orchestrator_freezes_readonly_and_clarifies_stateful_l1():
    pack = discover_packs()["demo-webapp"]

    # L1 multi-actor isolation scenario triggers interactive clarification before freezing
    session = understand_and_plan(pack, "帮我测一下多角色账号隔离与单页断网恢复")
    assert session.state == "CLARIFY"
    assert session.plan_digest == ""
    assert any(q.question_id == "confirm_stateful_scope" and q.blocking for q in session.clarifications)
    assert session.sub_goals[0].mode == "pack_v2_scenario"
    assert session.sub_goals[0].target_ref == "multi-actor-isolation-demo"

    # Attempting to execute before clarification must fail closed
    with pytest.raises(ValueError, match="unfrozen session"):
        asyncio.run(execute_frozen_plan(pack, session, expected_plan_digest="0" * 64))

    # Applying clarification freezes the plan with deterministic SHA256 digest
    frozen = apply_clarifications(pack, session, {"confirm_stateful_scope": "confirm_execute"})
    assert frozen.state == "PLAN_FROZEN"
    assert len(frozen.plan_digest) == 64

    # Tampered digest must be rejected fail-closed
    with pytest.raises(ValueError, match="plan_digest mismatch"):
        asyncio.run(execute_frozen_plan(pack, frozen, expected_plan_digest="f" * 64))


def test_nl_orchestrator_downgrades_or_blocks_production_writes():
    pack = discover_packs()["demo-webapp"]
    prod_session = understand_and_plan(pack, "在生产环境执行账号隔离与断网测试", environment="prod_readonly")
    assert prod_session.state == "CLARIFY"
    assert any(q.question_id == "prod_write_blocked" for q in prod_session.clarifications)

    # User chooses readonly_only -> safely downgrades to L0 and freezes
    downgraded = apply_clarifications(pack, prod_session, {"prod_write_blocked": "readonly_only"})
    assert downgraded.state == "PLAN_FROZEN"
    assert downgraded.risk_level == "L0"
    assert all(g.risk_level == "L0" for g in downgraded.sub_goals)


def test_nl_orchestrator_executes_all_target_clients_and_computes_release_verdict():
    pack = discover_packs()["demo-webapp"]
    session = understand_and_plan(
        pack,
        "执行账号隔离与单页断网",
        client_targets=["desktop_chromium", "android_real_chrome"],
        clarifications={"confirm_stateful_scope": "confirm_execute"},
    )
    assert session.state == "PLAN_FROZEN"

    visited_clients: list[str] = []

    async def ok_handler(ctx):
        if ctx["step"]["id"] == "S1-OPEN-SUPPORT":
            visited_clients.append(ctx["client_target"])
        return {"outcome": "PASS"}

    executor = PackV2ScenarioExecutor(
        {
            "navigate": ok_handler,
            "fault_inject": ok_handler,
            "audit_isolation": ok_handler,
            "verify_teardown": ok_handler,
        }
    )
    done = asyncio.run(
        execute_frozen_plan(
            pack,
            session,
            expected_plan_digest=session.plan_digest,
            scenario_executor=executor,
            human_confirmed=True,
        )
    )
    assert done.state == "REPORT"
    assert visited_clients == ["desktop_chromium", "android_real_chrome"]
    assert done.report is not None
    assert done.report["release_verdict"] == "GO"
    assert len(done.report["report_proof"]) == 64

    # If one client fails, release_verdict MUST be NO_GO
    async def fail_android(ctx):
        if ctx["client_target"] == "android_real_chrome":
            return {"outcome": "FAIL", "reason": "cross_account_leak"}
        return {"outcome": "PASS"}

    executor.register("audit_isolation", fail_android)
    failed = asyncio.run(
        execute_frozen_plan(
            pack,
            session,
            expected_plan_digest=session.plan_digest,
            scenario_executor=executor,
            human_confirmed=True,
        )
    )
    assert failed.report is not None
    assert failed.report["release_verdict"] == "NO_GO"
    assert failed.report["summary"]["failed"] == 1


def test_controlled_l1_mutation_enforces_prod_ban_teardown_and_preserves_fail():
    pack = discover_packs()["demo-webapp"]

    # 1. Production write unconditionally blocked
    prod_res = asyncio.run(
        execute_controlled_l1_mutation(
            pack,
            environment="prod_readonly",
            action_name="create_temp_record",
            mutate_fn=lambda: asyncio.sleep(0),  # type: ignore[arg-type]
            teardown_fn=lambda _: asyncio.sleep(0),  # type: ignore[arg-type]
            human_confirmed=True,
        )
    )
    assert prod_res["outcome"] == "BLOCKED" and prod_res["reason"] == "PROD_WRITE_FORBIDDEN"

    # 2. Missing teardown blocked when l1_require_teardown=True
    no_td = asyncio.run(
        execute_controlled_l1_mutation(
            pack,
            environment="test",
            action_name="create_temp_record",
            mutate_fn=lambda: asyncio.sleep(0),  # type: ignore[arg-type]
            teardown_fn=None,
            human_confirmed=True,
        )
    )
    assert no_td["outcome"] == "BLOCKED" and no_td["reason"] == "L1_TEARDOWN_REQUIRED"

    # 3. Happy path runs mutation + verified teardown
    events: list[str] = []

    async def mutate_ok():
        events.append("mutate")
        return {"outcome": "PASS", "created_id": "tmp-1"}

    async def teardown_ok(res):
        events.append(f"teardown:{res['created_id']}")
        return {"verified": True}

    ok_res = asyncio.run(
        execute_controlled_l1_mutation(
            pack,
            environment="test",
            action_name="create_temp_record",
            mutate_fn=mutate_ok,
            teardown_fn=teardown_ok,
            human_confirmed=True,
        )
    )
    assert ok_res["outcome"] == "PASS" and ok_res["teardown_verified"] is True
    assert events == ["mutate", "teardown:tmp-1"]

    # 4. Product FAIL must NOT be masked as BLOCKED even if teardown also fails
    async def mutate_fail():
        return {"outcome": "FAIL", "reason": "assertion_mismatch"}

    async def teardown_bad(_res):
        return {"verified": False}

    fail_res = asyncio.run(
        execute_controlled_l1_mutation(
            pack,
            environment="test",
            action_name="create_temp_record",
            mutate_fn=mutate_fail,
            teardown_fn=teardown_bad,
            human_confirmed=True,
        )
    )
    assert fail_res["outcome"] == "FAIL" and fail_res["teardown_verified"] is False


def test_react_primitive_bridge_and_subgoal_budget_loop():
    pack = discover_packs()["demo-webapp"]
    bridge = ReActPrimitiveBridge(pack, environment="test")

    media = asyncio.run(
        bridge.invoke(
            "audit_visible_media",
            {
                "images": [
                    {"status": "loaded", "complete": True, "natural_width": 200, "in_viewport": True},
                    {"status": "not_loaded", "complete": False, "in_viewport": False},
                ]
            },
        )
    )
    assert media["outcome"] == "PASS" and media["offscreen_not_loaded"] == 1

    goals = [
        SubGoalSpec(sub_goal_id="SG-01", title="G1", mode="react_subgoal", target_ref="r1", step_budget=3),
        SubGoalSpec(sub_goal_id="SG-02", title="G2", mode="react_subgoal", target_ref="r2", step_budget=3),
    ]

    async def step_runner(goal, turn):
        if turn == 2:
            return {"done": True, "outcome": "PASS", "reason": f"{goal.sub_goal_id}_done"}
        return {"done": False}

    loop_res = asyncio.run(run_subgoal_budgeted_loop(goals, step_runner, max_total_steps=10))
    assert loop_res["outcome"] == "PASS" and loop_res["total_turns_used"] == 4


def test_orchestrator_service_project_isolation_and_api_wiring():
    orchestrator_service.clear_sessions()
    created = orchestrator_service.create_plan(
        project_id=1,
        pack_slug="demo-webapp",
        instruction="只读核验首页与未知新功能布局",
    )
    assert created["state"] == "PLAN_FROZEN"
    sid = created["session_id"]

    # Another project MUST NOT access project 1's orchestration session
    with pytest.raises(APIException) as exc:
        orchestrator_service.get_session(project_id=2, session_id=sid)
    assert exc.value.http_status == 404

    # Verify router is mounted cleanly on FastAPI app & exposed in OpenAPI schema
    from app.main import app as fastapi_app

    paths = set(fastapi_app.openapi()["paths"].keys())
    assert "/api/v1/qa-agent/orchestrate/plan" in paths
    assert "/api/v1/qa-agent/orchestrate/{session_id}/clarify" in paths
    assert "/api/v1/qa-agent/orchestrate/{session_id}/execute" in paths
    assert "/api/v1/qa-agent/orchestrate/{session_id}" in paths
