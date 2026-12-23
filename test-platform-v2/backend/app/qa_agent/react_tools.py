"""ReAct Primitives Bridge, Controlled L1 Mutation + Teardown, and Sub-Goal Budget Runner.

100% project-agnostic: bridges VNext.11 primitives into ReAct / Orchestrator execution
without hardcoding any target business domain or selector.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from app.qa_agent.orchestrator import SubGoalSpec
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.primitives import (
    PackV2ScenarioExecutor,
    audit_accessibility_phases,
    audit_visible_media,
    evaluate_mobile_keyboard_and_lifecycle,
    validate_fault_receipt,
    verify_account_isolation,
)
from app.qa_agent.schema import ProjectPackConfig


async def execute_controlled_l1_mutation(
    pack: ProjectPackConfig,
    *,
    environment: str,
    action_name: str,
    mutate_fn: Callable[[], Awaitable[dict[str, Any]]],
    teardown_fn: Callable[[dict[str, Any] | None], Awaitable[dict[str, Any]]] | None,
    human_confirmed: bool = False,
) -> dict[str, Any]:
    """Execute one L1 test-environment mutation with unconditional prod ban and mandatory teardown."""
    env = pack.environments.get(environment)
    if env is None:
        return {
            "action": action_name,
            "outcome": "BLOCKED",
            "reason": f"unknown_environment:{environment}",
            "teardown_verified": False,
        }
    if env.is_production and pack.risk_policy.forbid_prod_writes:
        return {
            "action": action_name,
            "outcome": "BLOCKED",
            "reason": "PROD_WRITE_FORBIDDEN",
            "teardown_verified": False,
        }
    if pack.risk_policy.l1_require_template_approval and not human_confirmed:
        return {
            "action": action_name,
            "outcome": "BLOCKED",
            "reason": "L1_CONFIRMATION_REQUIRED",
            "teardown_verified": False,
        }
    if pack.risk_policy.l1_require_teardown and teardown_fn is None:
        return {
            "action": action_name,
            "outcome": "BLOCKED",
            "reason": "L1_TEARDOWN_REQUIRED",
            "teardown_verified": False,
        }

    mutation_result: dict[str, Any] | None = None
    mutation_error: str = ""
    teardown_verified = False
    teardown_error: str = ""
    teardown_result: dict[str, Any] = {}

    try:
        mutation_result = await mutate_fn()
    except Exception as exc:
        mutation_error = f"mutation_error:{type(exc).__name__}"
    finally:
        if teardown_fn is not None:
            try:
                teardown_result = await teardown_fn(mutation_result)
                teardown_verified = isinstance(teardown_result, dict) and teardown_result.get("verified") is True
            except Exception as exc:
                teardown_verified = False
                teardown_error = f"teardown_error:{type(exc).__name__}"
        else:
            teardown_verified = not pack.risk_policy.l1_require_teardown

    raw_out = (mutation_result or {}).get("outcome", "PASS")
    if mutation_error:
        outcome = "BLOCKED"
        reason = mutation_error
    elif raw_out == "FAIL":
        outcome = "FAIL"
        reason = str((mutation_result or {}).get("reason") or "")
        if not teardown_verified:
            reason = (reason + "; " + (teardown_error or "teardown_not_verified")).strip("; ")
    elif not teardown_verified:
        outcome = "BLOCKED"
        reason = teardown_error or "teardown_not_verified"
    else:
        outcome = raw_out if raw_out in ("PASS", "FAIL", "BLOCKED") else "BLOCKED"
        reason = str((mutation_result or {}).get("reason") or "")

    receipt = {
        "action": action_name,
        "pack_slug": pack.slug,
        "environment": environment,
        "outcome": outcome,
        "reason": reason,
        "teardown_verified": teardown_verified,
        "mutation_evidence": mutation_result or {},
        "teardown_evidence": teardown_result,
    }
    receipt["proof"] = stable_digest(receipt)
    return receipt


class ReActPrimitiveBridge:
    """First-class tool dispatcher exposing VNext.11 platform primitives to ReAct & Orchestrator."""

    TOOL_NAMES = frozenset(
        {
            "run_pack_v2_scenario",
            "audit_visible_media",
            "audit_account_isolation",
            "validate_fault_receipt",
            "audit_mobile_keyboard",
            "audit_accessibility",
        }
    )

    def __init__(
        self,
        pack: ProjectPackConfig,
        *,
        scenario_executor: PackV2ScenarioExecutor | None = None,
        environment: str = "test",
        batch_hash: str = "react-session",
    ) -> None:
        self.pack = pack
        self.scenario_executor = scenario_executor or PackV2ScenarioExecutor()
        self.environment = environment
        self.batch_hash = batch_hash

    async def invoke(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name not in self.TOOL_NAMES:
            raise ValueError(f"Unknown primitive tool: {tool_name}")

        env = self.pack.environments.get(self.environment)
        is_prod = bool(env and env.is_production)

        if tool_name == "run_pack_v2_scenario":
            return await self.scenario_executor.execute(
                self.pack,
                str(args["scenario_id"]),
                batch_hash=str(args.get("batch_hash") or self.batch_hash),
                client_target=str(args.get("client_target") or "desktop_chromium"),
                human_confirmed=bool(args.get("human_confirmed", False)),
            )
        if tool_name == "audit_visible_media":
            return audit_visible_media(
                args.get("images"),
                pending_count=args.get("pending_count"),
                observation_timed_out=bool(args.get("observation_timed_out", False)),
            )
        if tool_name == "audit_account_isolation":
            return verify_account_isolation(
                before_surface=args.get("before_surface") or {},
                after_surface=args.get("after_surface") or {},
                owner_avatars=args.get("owner_avatars"),
                stale_surface=args.get("stale_surface"),
                unread_pair=args.get("unread_pair"),
            )
        if tool_name == "validate_fault_receipt":
            return validate_fault_receipt(
                str(args.get("fault_mode") or ""),
                args.get("receipt") or {},
                is_production=is_prod,
            )
        if tool_name == "audit_mobile_keyboard":
            return evaluate_mobile_keyboard_and_lifecycle(args.get("probe") or {})
        return audit_accessibility_phases(
            args.get("phase_snapshots") or {},
            queue_perceived=args.get("queue_perceived"),
            error_linked=args.get("error_linked"),
            focus_preserved=args.get("focus_preserved"),
            os_transcript=args.get("os_transcript"),
        )


async def run_subgoal_budgeted_loop(
    sub_goals: list[SubGoalSpec],
    step_runner: Callable[[SubGoalSpec, int], Awaitable[dict[str, Any]]],
    *,
    max_total_steps: int = 30,
) -> dict[str, Any]:
    """Run hierarchical sub-goals with per-goal and global step budgets (no flat 10-turn cliff)."""
    total_used = 0
    results: list[dict[str, Any]] = []

    for goal in sub_goals:
        goal_steps: list[dict[str, Any]] = []
        goal_outcome = "BLOCKED"
        goal_reason = "budget_exhausted"
        for turn in range(1, goal.step_budget + 1):
            if total_used >= max_total_steps:
                goal_outcome = "BLOCKED"
                goal_reason = "global_step_budget_exhausted"
                break
            total_used += 1
            try:
                res = await step_runner(goal, turn)
            except Exception as exc:
                goal_steps.append({"turn": turn, "outcome": "BLOCKED", "reason": f"step_error:{type(exc).__name__}"})
                goal_outcome = "BLOCKED"
                goal_reason = f"step_error:{type(exc).__name__}"
                break
            goal_steps.append({"turn": turn, **res})
            if res.get("done") is True:
                raw = res.get("outcome", "BLOCKED")
                goal_outcome = raw if raw in ("PASS", "FAIL", "BLOCKED") else "BLOCKED"
                goal_reason = str(res.get("reason") or "")
                break
        results.append(
            {
                "sub_goal_id": goal.sub_goal_id,
                "title": goal.title,
                "outcome": goal_outcome,
                "reason": goal_reason,
                "turns_used": len(goal_steps),
                "step_budget": goal.step_budget,
                "steps": goal_steps,
            }
        )

    outcomes = [r["outcome"] for r in results]
    overall = (
        "FAIL"
        if "FAIL" in outcomes
        else "PASS"
        if (outcomes and all(o == "PASS" for o in outcomes))
        else "BLOCKED"
    )
    return {
        "outcome": overall,
        "total_turns_used": total_used,
        "max_total_steps": max_total_steps,
        "sub_goals": results,
    }
