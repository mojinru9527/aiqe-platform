"""Generic Pack v2 Scenario Executor: drives any Project Pack through registered platform primitives."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from app.qa_agent.evidence_values import mapping_or_empty
from app.qa_agent.pack_loader import stable_digest, validate_pack_security
from app.qa_agent.resilience import CircuitBreaker, run_with_flaky_discrimination
from app.qa_agent.schema import ProjectPackConfig, ScenarioActionSpec, ScenarioSpec

PrimitiveHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
_MUTATING_PRIMITIVES = frozenset({"fault_inject", "multi_actor_race", "verify_teardown"})


class PackV2ScenarioExecutor:
    """Executes declarative Pack v2 scenarios with TargetBoundary/RiskPolicy guards & sealed receipts."""

    def __init__(self, handlers: dict[str, PrimitiveHandler] | None = None) -> None:
        self._handlers: dict[str, PrimitiveHandler] = dict(handlers or {})

    def register(self, primitive: str, handler: PrimitiveHandler) -> None:
        self._handlers[primitive] = handler

    async def execute(
        self,
        pack: ProjectPackConfig,
        scenario_id: str,
        *,
        batch_hash: str,
        client_target: str = "desktop_chromium",
        human_confirmed: bool = False,
        circuit_breaker: CircuitBreaker | None = None,
        max_retries: int = 0,
    ) -> dict[str, Any]:
        violations = validate_pack_security(pack)
        if violations:
            raise ValueError("Pack security blocked execution: " + "; ".join(violations))

        scenario: ScenarioSpec | None = pack.scenarios.get(scenario_id)
        if scenario is None:
            raise KeyError(f"Scenario {scenario_id!r} not found in pack {pack.slug!r}")

        env = pack.environments.get(scenario.environment)
        if env and env.is_production and (scenario.risk_level != "L0" or scenario.fault_modes):
            return {
                "scenario_id": scenario.scenario_id,
                "pack_slug": pack.slug,
                "client_target": client_target,
                "outcome": "BLOCKED",
                "reason": "PROD_WRITE_FORBIDDEN",
                "steps": [],
                "teardown": [],
                "proof": stable_digest([batch_hash, pack.slug, scenario.scenario_id, "PROD_WRITE_FORBIDDEN"]),
            }

        if scenario.risk_level == "L1" and pack.risk_policy.l1_require_teardown and not scenario.teardown_steps:
            return {
                "scenario_id": scenario.scenario_id,
                "pack_slug": pack.slug,
                "client_target": client_target,
                "outcome": "BLOCKED",
                "reason": "L1_TEARDOWN_REQUIRED",
                "steps": [],
                "teardown": [],
                "proof": stable_digest([batch_hash, pack.slug, scenario.scenario_id, "L1_TEARDOWN_REQUIRED"]),
            }

        if scenario.risk_level == "L2" and pack.risk_policy.l2_require_human_confirm and not human_confirmed:
            return {
                "scenario_id": scenario.scenario_id,
                "pack_slug": pack.slug,
                "client_target": client_target,
                "outcome": "BLOCKED",
                "reason": "L2_HUMAN_CONFIRM_REQUIRED",
                "steps": [],
                "teardown": [],
                "proof": stable_digest([batch_hash, pack.slug, scenario.scenario_id, "L2_HUMAN_CONFIRM_REQUIRED"]),
            }

        step_results: list[dict[str, Any]] = []
        teardown_results: list[dict[str, Any]] = []
        self_heal_events: list[dict[str, Any]] = []
        flaky_events: list[dict[str, Any]] = []
        state: dict[str, Any] = {}

        async def _run_step(step: ScenarioActionSpec) -> dict[str, Any]:
            handler = self._handlers.get(step.primitive)
            if handler is None:
                return {
                    "step_id": step.id,
                    "primitive": step.primitive,
                    "outcome": "BLOCKED",
                    "reason": f"primitive_not_bound:{step.primitive}",
                }
            ui_control = (
                pack.resolve_ui_control(step.page_ref, step.control_ref).model_dump(mode="json")
                if step.page_ref and step.control_ref
                else None
            )
            ui_page = pack.ui_map[step.page_ref].model_dump(mode="json") if step.page_ref in pack.ui_map else None
            actor = pack.actors[step.actor].model_dump(mode="json") if step.actor in pack.actors else None
            oracles = [pack.oracles[oid].model_dump(mode="json") for oid in step.oracle_refs if oid in pack.oracles]
            ctx = {
                "pack_slug": pack.slug,
                "scenario_id": scenario.scenario_id,
                "environment": env.model_dump(mode="json") if env else {},
                "is_production": bool(env and env.is_production),
                "client_target": step.client_target or client_target,
                "step": step.model_dump(mode="json"),
                "ui_page": ui_page,
                "ui_control": ui_control,
                "actor": actor,
                "oracles": oracles,
                "state": state,
                "prior_teardown_steps": list(teardown_results),
            }
            try:
                res = await handler(ctx)
            except Exception as exc:
                return {
                    "step_id": step.id,
                    "primitive": step.primitive,
                    "outcome": "BLOCKED",
                    "reason": f"handler_error:{type(exc).__name__}",
                    "evidence": {},
                }
            outcome = res.get("outcome", "BLOCKED")
            if outcome not in ("PASS", "FAIL", "BLOCKED"):
                outcome = "BLOCKED"
            evidence = dict(res.get("evidence") or {})
            if isinstance(res.get("self_heal"), dict) and "self_heal" not in evidence:
                evidence["self_heal"] = res["self_heal"]
            return {
                "step_id": step.id,
                "primitive": step.primitive,
                "outcome": outcome,
                "reason": str(res.get("reason") or ""),
                "evidence": evidence,
            }

        try:
            for step in scenario.steps:
                is_mutating = bool(scenario.risk_level != "L0" or step.primitive in _MUTATING_PRIMITIVES)
                if circuit_breaker is not None or max_retries > 0:
                    row = await run_with_flaky_discrimination(
                        lambda _attempt, _s=step: _run_step(_s),
                        step_id=step.id,
                        max_retries=max_retries,
                        is_mutating=is_mutating,
                        circuit_breaker=circuit_breaker,
                    )
                    row.setdefault("primitive", step.primitive)
                    row.setdefault("evidence", {})
                else:
                    row = await _run_step(step)
                step_results.append(row)
                ev = mapping_or_empty(row.get("evidence"))
                if isinstance(ev.get("self_heal"), dict):
                    self_heal_events.append(
                        {
                            "step_id": step.id,
                            "client_target": client_target,
                            **ev["self_heal"],
                        }
                    )
                if row.get("classification") == "FLAKY" or row.get("flaky") is True:
                    flaky_events.append(
                        {
                            "step_id": step.id,
                            "primitive": step.primitive,
                            "client_target": client_target,
                            "attempts": row.get("attempts", 2),
                            "flaky_reason": row.get("flaky_reason", ""),
                            "classification": "FLAKY",
                            "review_required": True,
                        }
                    )
                if row["outcome"] == "FAIL":
                    break
        finally:
            for tstep in scenario.teardown_steps:
                teardown_results.append(await _run_step(tstep))

        outcomes = [r["outcome"] for r in step_results]
        teardown_failed = any(r["outcome"] != "PASS" for r in teardown_results)
        if "FAIL" in outcomes:
            overall = "FAIL"
        elif teardown_failed or not outcomes or any(o != "PASS" for o in outcomes):
            overall = "BLOCKED"
        else:
            overall = "PASS"

        payload = {
            "scenario_id": scenario.scenario_id,
            "pack_slug": pack.slug,
            "batch_hash": batch_hash,
            "client_target": client_target,
            "outcome": overall,
            "teardown_verified": not teardown_failed,
            "steps": step_results,
            "teardown": teardown_results,
            "resilience": {
                "self_heal_events": self_heal_events,
                "flaky_events": flaky_events,
                "circuit_breaker": circuit_breaker.snapshot() if circuit_breaker is not None else None,
                "review_required": bool(self_heal_events or flaky_events),
            },
        }
        payload["proof"] = stable_digest(payload)
        return payload
