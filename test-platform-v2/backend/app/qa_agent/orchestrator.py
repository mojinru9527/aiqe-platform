"""Unified Natural-Language Senior QA Orchestrator State Machine (100% project-agnostic).

Lifecycle:
    UNDERSTAND -> CLARIFY (optional multi-turn) -> PLAN_FROZEN -> EXECUTE -> TRIAGE -> REPORT

Unifies Pack v2 scenarios, declarative v1 suites, and bounded ReAct sub-goals under
one fail-closed planning, clarification, execution, and release-triage engine.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.qa_agent.evidence_values import mapping_or_empty
from app.qa_agent.pack_loader import stable_digest, validate_pack_security
from app.qa_agent.primitives.executor import PackV2ScenarioExecutor
from app.qa_agent.repro_pack import build_fullstack_repro_pack, compute_defect_fingerprint
from app.qa_agent.resilience import CircuitBreaker, run_with_flaky_discrimination
from app.qa_agent.risk_policy import compute_effective_risk
from app.qa_agent.root_cause_drilldown import run_root_cause_drilldown
from app.qa_agent.schema import ProjectPackConfig, RiskLevel

OrchestratorState = Literal[
    "UNDERSTAND",
    "CLARIFY",
    "PLAN_FROZEN",
    "EXECUTE",
    "TRIAGE",
    "REPORT",
    "CANCELLED",
]
SubGoalMode = Literal["business_check", "pack_v2_scenario", "declarative_suite", "react_subgoal", "code_act_sandbox"]
ReleaseVerdict = Literal["GO", "NO_GO", "NEEDS_INFO"]

_STATEFUL_HINT_RE = re.compile(
    r"(?:断网|离线|限频|写入|修改|删除|回滚|隔离|换号|转交|故障注入|offline|fault|mutation|write|rollback|isolation)",
    re.IGNORECASE,
)
_READONLY_HINT_RE = re.compile(r"(?:只读|仅查看|只规划|不发送|不写入|readonly|read-only|plan only)", re.IGNORECASE)
_MULTI_CLIENT_HINT_RE = re.compile(r"(?:四端|多端|跨端|全端|cross[- ]?end|multi[- ]?client)", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9_-]{2,}|[\u4e00-\u9fff]{2,}", re.IGNORECASE)

# Generic domain-agnostic semantic synonyms mapping NL intent to Pack tags/categories
_GENERIC_INTENT_HINTS: tuple[tuple[re.Pattern[str], set[str]], ...] = (
    (re.compile(r"图片|媒体|加载|视觉|image|media|visual", re.IGNORECASE), {"media", "news", "readonly"}),
    (re.compile(r"资讯|新闻|文章|列表|feed|news|article", re.IGNORECASE), {"news", "readonly", "smoke"}),
    (
        re.compile(
            r"隔离|换号|多角色|并发|断网|离线|客服|isolation|offline|race|multi[- ]?actor|support",
            re.IGNORECASE,
        ),
        {"isolation", "offline", "pack-v2", "support"},
    ),
    (re.compile(r"冒烟|核心|主链路|smoke|core", re.IGNORECASE), {"smoke"}),
)


class ClarificationQuestion(BaseModel):
    question_id: str
    prompt: str
    options: list[str] = Field(default_factory=list)
    blocking: bool = True
    resolved: bool = False
    answer: Any = None


class SubGoalSpec(BaseModel):
    sub_goal_id: str
    title: str
    mode: SubGoalMode
    target_ref: str
    risk_level: RiskLevel = "L0"
    requires_teardown: bool = False
    required_roles: list[str] = Field(default_factory=list)
    client_targets: list[str] = Field(default_factory=lambda: ["desktop_chromium"])
    oracle_refs: list[str] = Field(default_factory=list)
    step_budget: int = Field(default=6, ge=1, le=20)
    instruction_excerpt: str = ""
    original_instruction: str = ""
    business_plan: dict[str, Any] | None = None
    block_reason: str = ""
    version_id: str | None = None


class OrchestrationSession(BaseModel):
    session_id: str
    pack_slug: str
    instruction: str
    environment: str = "test"
    state: OrchestratorState = "UNDERSTAND"
    risk_level: RiskLevel = "L0"
    client_targets: list[str] = Field(default_factory=lambda: ["desktop_chromium"])
    sub_goals: list[SubGoalSpec] = Field(default_factory=list)
    clarifications: list[ClarificationQuestion] = Field(default_factory=list)
    plan_digest: str = ""
    planning_provenance: dict[str, Any] = Field(default_factory=dict)
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    request_context: dict[str, Any] = Field(default_factory=dict)
    revision_id: str | None = None
    case_ids: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    report: dict[str, Any] | None = None


def _extract_tokens(text: str) -> set[str]:
    low = (text or "").lower()
    raw = set(_TOKEN_RE.findall(low))
    tokens = set(raw)
    for tok in raw:
        # Also include 2-char CJK bigrams so natural Chinese phrases match tags/names cleanly.
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", tok):
            for i in range(len(tok) - 1):
                tokens.add(tok[i : i + 2])
    for pattern, hints in _GENERIC_INTENT_HINTS:
        if pattern.search(low):
            tokens.update(hints)
    return tokens


def _score_match(query_tokens: set[str], *fields: str) -> int:
    if not query_tokens:
        return 0
    haystack = " ".join(f for f in fields if f).lower()
    hay_tokens = _extract_tokens(haystack)
    score = len(query_tokens & hay_tokens)
    for tok in query_tokens:
        if len(tok) >= 3 and tok in haystack:
            score += 2
    return score


def _compute_plan_digest(session: OrchestrationSession) -> str:
    canonical = {
        "pack_slug": session.pack_slug,
        "environment": session.environment,
        "risk_level": session.risk_level,
        "client_targets": session.client_targets,
        "instruction": session.instruction,
        "inputs": session.request_context,
        "knowledge": session.planning_provenance,
        "sub_goals": [g.model_dump(mode="json") for g in session.sub_goals],
        "resolved_clarifications": {c.question_id: c.answer for c in session.clarifications if c.resolved},
    }
    return stable_digest(canonical)


def understand_and_plan(
    pack: ProjectPackConfig,
    instruction: str,
    *,
    environment: str = "test",
    client_targets: list[str] | None = None,
    clarifications: dict[str, Any] | None = None,
    session_id: str | None = None,
) -> OrchestrationSession:
    """Parse an NL test request against any Project Pack into a bounded, risk-tiered plan."""
    violations = validate_pack_security(pack)
    if violations:
        raise ValueError("Pack security validation failed: " + "; ".join(violations))

    text = (instruction or "").strip()
    if len(text) < 2:
        raise ValueError("instruction must be at least 2 characters")

    env = pack.environments.get(environment)
    is_prod = bool(env and env.is_production)
    readonly_requested = bool(_READONLY_HINT_RE.search(text))
    stateful_requested = bool(_STATEFUL_HINT_RE.search(text)) and not readonly_requested
    query_tokens = _extract_tokens(text)

    # 1. Rank Pack v2 scenarios declaratively
    scored_scenarios: list[tuple[int, str]] = []
    for sid, sc in pack.scenarios.items():
        if readonly_requested and (sc.risk_level != "L0" or sc.fault_modes):
            continue
        score = _score_match(
            query_tokens,
            sid,
            sc.name,
            sc.description,
            " ".join(sc.tags),
            " ".join(sc.oracle_refs),
            " ".join(s.title for s in sc.steps),
        )
        if score > 0:
            scored_scenarios.append((score, sid))
    scored_scenarios.sort(key=lambda item: (-item[0], item[1]))

    # 2. Rank declarative v1 suites declaratively (excluding local-mock-only)
    scored_suites: list[tuple[int, str]] = []
    for sid, suite in pack.suites.items():
        if "local-mock-only" in suite.tags:
            continue
        eff_risk = compute_effective_risk(pack, suite)
        if readonly_requested and eff_risk != "L0":
            continue
        score = _score_match(
            query_tokens,
            sid,
            suite.name,
            suite.description,
            suite.category,
            " ".join(suite.tags),
        )
        if score > 0:
            scored_suites.append((score, sid))
    scored_suites.sort(key=lambda item: (-item[0], item[1]))

    sub_goals: list[SubGoalSpec] = []
    resolved_clients = list(client_targets) if client_targets else []

    if scored_scenarios:
        top_score = scored_scenarios[0][0]
        for score, sid in scored_scenarios[:3]:
            if score < max(2, top_score - 2):
                continue
            sc = pack.scenarios[sid]
            targets = resolved_clients or list(sc.target_clients or ["desktop_chromium"])
            sub_goals.append(
                SubGoalSpec(
                    sub_goal_id=f"SG-{len(sub_goals) + 1:02d}",
                    title=sc.name,
                    mode="pack_v2_scenario",
                    target_ref=sid,
                    risk_level=sc.risk_level,
                    requires_teardown=bool(sc.teardown_steps) or sc.risk_level in ("L1", "L2"),
                    client_targets=targets,
                    oracle_refs=list(sc.oracle_refs),
                    step_budget=max(4, len(sc.steps) + len(sc.teardown_steps)),
                    instruction_excerpt=text[:240],
                )
            )
    elif scored_suites and (
        scored_suites[0][0] >= 4 or scored_suites[0][1].lower() in text.lower()
    ):
        top_score = scored_suites[0][0]
        for score, sid in scored_suites[:2]:
            if score < max(4, top_score - 2) and sid.lower() not in text.lower():
                continue
            suite = pack.suites[sid]
            eff_risk = compute_effective_risk(pack, suite)
            sub_goals.append(
                SubGoalSpec(
                    sub_goal_id=f"SG-{len(sub_goals) + 1:02d}",
                    title=suite.name,
                    mode="declarative_suite",
                    target_ref=sid,
                    risk_level=eff_risk,
                    requires_teardown=eff_risk in ("L1", "L2"),
                    client_targets=resolved_clients or ["desktop_chromium"],
                    step_budget=max(4, len(suite.steps)),
                    instruction_excerpt=text[:240],
                )
            )
    else:
        # Synthesize bounded read-only ReAct exploration sub-goal for novel requirements
        sub_goals.append(
            SubGoalSpec(
                sub_goal_id="SG-01",
                title=f"自主探索与核验：{text[:60]}",
                mode="react_subgoal",
                target_ref="react:bounded_readonly",
                risk_level="L0",
                requires_teardown=False,
                client_targets=resolved_clients or ["desktop_chromium"],
                step_budget=6,
                instruction_excerpt=text[:240],
            )
        )

    for goal in sub_goals:
        goal.original_instruction = text
    risks = {g.risk_level for g in sub_goals}
    overall_risk: RiskLevel = "L2" if "L2" in risks else ("L1" if "L1" in risks else "L0")
    effective_clients = resolved_clients or list(
        dict.fromkeys(c for g in sub_goals for c in g.client_targets)
    ) or ["desktop_chromium"]

    questions: list[ClarificationQuestion] = []
    if is_prod and (overall_risk != "L0" or stateful_requested):
        if env and env.prod_write_mode == "CONTROLLED_CANARY":
            questions.append(
                ClarificationQuestion(
                    question_id="confirm_prod_canary",
                    prompt=(
                        "目标环境为生产受控金丝雀写模式（CONTROLLED_CANARY），"
                        "将强制校验 canary_owned 专属号、隔离标签、零重试与零残留对账。请确认操作方式："
                    ),
                    options=["confirm_prod_canary", "switch_to_test", "readonly_only"],
                    blocking=True,
                )
            )
        else:
            questions.append(
                ClarificationQuestion(
                    question_id="prod_write_blocked",
                    prompt="目标环境为生产环境，平台禁止在生产执行写入或故障注入。请切换至测试环境或改为纯只读检查。",
                    options=["switch_to_test", "readonly_only"],
                    blocking=True,
                )
            )
    elif overall_risk in ("L1", "L2") or (stateful_requested and overall_risk == "L0"):
        questions.append(
            ClarificationQuestion(
                question_id="confirm_stateful_scope",
                prompt=(
                    f"本次计划包含 {overall_risk} 级受控操作（含强制清理回滚），"
                    f"是否确认在 `{environment}` 环境执行？"
                ),
                options=["confirm_execute", "downgrade_readonly"],
                blocking=True,
            )
        )
    if _MULTI_CLIENT_HINT_RE.search(text) and not client_targets and len(effective_clients) > 1:
        questions.append(
            ClarificationQuestion(
                question_id="target_clients",
                prompt=f"检测到跨端测试需求，请确认本次实测终端集合（默认：{', '.join(effective_clients)}）。",
                options=effective_clients,
                blocking=False,
            )
        )

    session = OrchestrationSession(
        session_id=session_id or f"orch-{uuid.uuid4().hex[:12]}",
        pack_slug=pack.slug,
        instruction=text,
        environment=environment,
        state="UNDERSTAND",
        risk_level=overall_risk,
        client_targets=effective_clients,
        sub_goals=sub_goals,
        clarifications=questions,
    )

    if clarifications:
        session = apply_clarifications(pack, session, clarifications)
    else:
        has_blocking = any(q.blocking and not q.resolved for q in session.clarifications)
        session.state = "CLARIFY" if has_blocking else "PLAN_FROZEN"
        if session.state == "PLAN_FROZEN":
            session.plan_digest = _compute_plan_digest(session)
    return session


def apply_clarifications(
    pack: ProjectPackConfig,
    session: OrchestrationSession,
    answers: dict[str, Any],
) -> OrchestrationSession:
    """Apply user answers to pending clarifications and freeze plan once all blockers resolve."""
    updated = session.model_copy(deep=True)
    for q in updated.clarifications:
        if q.question_id not in answers:
            continue
        ans = answers[q.question_id]
        q.answer = ans
        if q.question_id in ("prod_write_blocked", "confirm_prod_canary"):
            if q.question_id == "confirm_prod_canary" and ans in ("confirm_prod_canary", True, "yes"):
                updated.risk_level = "L2"
                q.resolved = True
            elif ans == "switch_to_test" and "test" in pack.environments and not pack.environments["test"].is_production:
                updated.environment = "test"
                q.resolved = True
            elif ans == "readonly_only":
                updated.sub_goals = [g for g in updated.sub_goals if g.risk_level == "L0"]
                if not updated.sub_goals:
                    updated.sub_goals = [
                        SubGoalSpec(
                            sub_goal_id="SG-01",
                            title=f"只读核验：{updated.instruction[:60]}",
                            mode="react_subgoal",
                            target_ref="react:bounded_readonly",
                            risk_level="L0",
                            client_targets=list(updated.client_targets),
                            step_budget=6,
                            instruction_excerpt=updated.instruction[:240],
                        )
                    ]
                updated.risk_level = "L0"
                q.resolved = True
        elif q.question_id == "confirm_stateful_scope":
            if ans in ("confirm_execute", True, "yes"):
                q.resolved = True
            elif ans == "downgrade_readonly":
                updated.sub_goals = [g for g in updated.sub_goals if g.risk_level == "L0"]
                if not updated.sub_goals:
                    updated.sub_goals = [
                        SubGoalSpec(
                            sub_goal_id="SG-01",
                            title=f"只读核验：{updated.instruction[:60]}",
                            mode="react_subgoal",
                            target_ref="react:bounded_readonly",
                            risk_level="L0",
                            client_targets=list(updated.client_targets),
                            step_budget=6,
                            instruction_excerpt=updated.instruction[:240],
                        )
                    ]
                updated.risk_level = "L0"
                q.resolved = True
        elif q.question_id == "target_clients":
            if isinstance(ans, list) and ans:
                updated.client_targets = [str(c) for c in ans]
                for g in updated.sub_goals:
                    g.client_targets = list(updated.client_targets)
            q.resolved = True
        else:
            q.resolved = True

    updated.updated_at = datetime.now(UTC).isoformat()
    has_blocking = any(q.blocking and not q.resolved for q in updated.clarifications)
    updated.state = "CLARIFY" if has_blocking else "PLAN_FROZEN"
    updated.plan_digest = _compute_plan_digest(updated) if updated.state == "PLAN_FROZEN" else ""
    return updated


def _collect_resilience_and_telemetry(
    res: dict[str, Any],
    *,
    self_heal_events: list[dict[str, Any]],
    flaky_events: list[dict[str, Any]],
    network_events: list[dict[str, Any]],
    console_errors: list[Any],
    ws_frames: list[dict[str, Any]],
) -> None:
    if not isinstance(res, dict):
        return
    clients = res.get("clients") if isinstance(res.get("clients"), dict) else None
    containers = list(clients.values()) if clients else [res]
    for container in containers:
        if not isinstance(container, dict):
            continue
        rs = mapping_or_empty(container.get("resilience"))
        self_heal_events.extend(rs.get("self_heal_events") or [])
        flaky_events.extend(rs.get("flaky_events") or [])
        if isinstance(container.get("self_heal"), dict):
            self_heal_events.append(container["self_heal"])
        if container.get("classification") == "FLAKY" or container.get("flaky") is True:
            flaky_events.append(
                {
                    "step_id": container.get("step_id", ""),
                    "attempts": container.get("attempts", 2),
                    "flaky_reason": container.get("flaky_reason", ""),
                    "classification": "FLAKY",
                    "review_required": True,
                }
            )
        network_events.extend(container.get("network_events") or [])
        console_errors.extend(container.get("console_errors") or [])
        ws_frames.extend(container.get("ws_frames") or [])


async def execute_frozen_plan(
    pack: ProjectPackConfig,
    session: OrchestrationSession,
    *,
    expected_plan_digest: str,
    scenario_executor: PackV2ScenarioExecutor | None = None,
    suite_runner: Callable[[ProjectPackConfig, SubGoalSpec], Awaitable[dict[str, Any]]] | None = None,
    react_runner: Callable[[ProjectPackConfig, SubGoalSpec], Awaitable[dict[str, Any]]] | None = None,
    sandbox_runner: Callable[[ProjectPackConfig, SubGoalSpec], Awaitable[dict[str, Any]]] | None = None,
    config_snapshot_fetcher: Callable[[], dict[str, Any]] | None = None,
    human_confirmed: bool = False,
    circuit_breaker: CircuitBreaker | None = None,
    max_retries: int = 0,
    existing_fingerprints: Iterable[str] = (),
    known_secrets: Iterable[str] = (),
) -> OrchestrationSession:
    """Execute a frozen plan fail-closed and transition through EXECUTE -> TRIAGE -> REPORT."""
    if session.state != "PLAN_FROZEN" or not session.plan_digest:
        raise ValueError("Cannot execute unfrozen session; resolve blocking clarifications first")
    if expected_plan_digest != session.plan_digest or expected_plan_digest != _compute_plan_digest(session):
        raise ValueError("plan_digest mismatch; plan was modified or stale")

    env = pack.environments.get(session.environment)
    if env and env.is_production and session.risk_level != "L0":
        if env.prod_write_mode != "CONTROLLED_CANARY":
            raise PermissionError("PROD_WRITE_FORBIDDEN: cannot execute mutating plan on production")
        if not human_confirmed:
            raise PermissionError("PROD_CANARY_HUMAN_CONFIRM_REQUIRED: human_confirmed=True is required on production")
        if int(max_retries) != 0:
            raise PermissionError("PROD_CANARY_RETRY_FORBIDDEN: max_retries must be 0 on production")

    running = session.model_copy(deep=True)
    running.state = "EXECUTE"
    sub_results: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    self_heal_events: list[dict[str, Any]] = []
    flaky_events: list[dict[str, Any]] = []
    network_events: list[dict[str, Any]] = []
    console_errors: list[Any] = []
    ws_frames: list[dict[str, Any]] = []

    for goal in running.sub_goals:
        if circuit_breaker is not None and circuit_breaker.is_open():
            cb_res = circuit_breaker.short_circuit_response(goal.sub_goal_id)
            row = {
                "sub_goal_id": goal.sub_goal_id,
                "title": goal.title,
                "mode": goal.mode,
                "target_ref": goal.target_ref,
                "risk_level": goal.risk_level,
                "client_targets": list(goal.client_targets),
                "outcome": "BLOCKED",
                "reason": cb_res["reason"],
                "teardown_verified": True,
                "evidence": cb_res,
            }
            sub_results.append(row)
            findings.append(
                {
                    "sub_goal_id": goal.sub_goal_id,
                    "target_ref": goal.target_ref,
                    "severity": "P1",
                    "outcome": "BLOCKED",
                    "reason": row["reason"],
                    "summary": f"{goal.title}: {row['reason']}",
                    "fingerprint": compute_defect_fingerprint(
                        pack_slug=running.pack_slug,
                        target_ref=goal.target_ref,
                        sub_goal_id=goal.sub_goal_id,
                        outcome="BLOCKED",
                        reason=row["reason"],
                    ),
                }
            )
            continue

        if goal.risk_level == "L2" and not human_confirmed:
            sub_results.append(
                {
                    "sub_goal_id": goal.sub_goal_id,
                    "title": goal.title,
                    "mode": goal.mode,
                    "target_ref": goal.target_ref,
                    "outcome": "BLOCKED",
                    "reason": "L2_HUMAN_CONFIRM_REQUIRED",
                    "teardown_verified": True,
                    "evidence": {},
                }
            )
            continue

        res: dict[str, Any]
        if goal.mode == "pack_v2_scenario":
            if scenario_executor is None:
                res = {"outcome": "BLOCKED", "reason": "scenario_executor_not_bound", "teardown_verified": False}
            else:
                targets = goal.client_targets or ["desktop_chromium"]
                per_client: dict[str, dict[str, Any]] = {}
                for client in targets:
                    per_client[client] = await scenario_executor.execute(
                        pack,
                        goal.target_ref,
                        batch_hash=running.plan_digest,
                        client_target=client,
                        human_confirmed=human_confirmed,
                        circuit_breaker=circuit_breaker,
                        max_retries=max_retries,
                    )
                c_outcomes = [r.get("outcome", "BLOCKED") for r in per_client.values()]
                c_teardown = all(r.get("teardown_verified") is True for r in per_client.values())
                agg_outcome = (
                    "FAIL"
                    if "FAIL" in c_outcomes
                    else "PASS"
                    if (c_outcomes and all(o == "PASS" for o in c_outcomes) and c_teardown)
                    else "BLOCKED"
                )
                first_reason = next((r.get("reason") for r in per_client.values() if r.get("reason")), "")
                if not first_reason:
                    for client_res in per_client.values():
                        for st in client_res.get("steps") or []:
                            if st.get("outcome") != "PASS" and st.get("reason"):
                                first_reason = str(st["reason"])
                                break
                        if first_reason:
                            break
                res = {
                    "outcome": agg_outcome,
                    "reason": first_reason,
                    "teardown_verified": c_teardown,
                    "clients": per_client,
                }
        elif goal.mode == "declarative_suite":
            if suite_runner is None:
                res = {"outcome": "BLOCKED", "reason": "suite_runner_not_bound"}
            elif circuit_breaker is not None or max_retries > 0:
                res = await run_with_flaky_discrimination(
                    lambda _attempt, _g=goal: suite_runner(pack, _g),
                    step_id=goal.sub_goal_id,
                    max_retries=max_retries,
                    is_mutating=(goal.risk_level != "L0"),
                    circuit_breaker=circuit_breaker,
                )
            else:
                res = await suite_runner(pack, goal)
        elif goal.mode == "code_act_sandbox":
            if sandbox_runner is None:
                res = {"outcome": "BLOCKED", "reason": "sandbox_runner_not_bound"}
            else:
                res = await sandbox_runner(pack, goal)
        else:
            if react_runner is None:
                res = {"outcome": "BLOCKED", "reason": "react_runner_not_bound"}
            elif circuit_breaker is not None or max_retries > 0:
                res = await run_with_flaky_discrimination(
                    lambda _attempt, _g=goal: react_runner(pack, _g),
                    step_id=goal.sub_goal_id,
                    max_retries=max_retries,
                    is_mutating=(goal.risk_level != "L0"),
                    circuit_breaker=circuit_breaker,
                )
            else:
                res = await react_runner(pack, goal)

        _collect_resilience_and_telemetry(
            res,
            self_heal_events=self_heal_events,
            flaky_events=flaky_events,
            network_events=network_events,
            console_errors=console_errors,
            ws_frames=ws_frames,
        )

        outcome = res.get("outcome", "BLOCKED")
        if outcome not in ("PASS", "FAIL", "BLOCKED"):
            outcome = "BLOCKED"
        teardown_ok = (res.get("teardown_verified") is True) if goal.requires_teardown else (
            res.get("teardown_verified") is not False
        )
        if not teardown_ok and outcome == "PASS":
            outcome = "BLOCKED"
        row = {
            "sub_goal_id": goal.sub_goal_id,
            "title": goal.title,
            "mode": goal.mode,
            "target_ref": goal.target_ref,
            "risk_level": goal.risk_level,
            "client_targets": list(goal.client_targets),
            "outcome": outcome,
            "reason": str(res.get("reason") or ("" if teardown_ok else "teardown_not_verified")),
            "teardown_verified": teardown_ok,
            "evidence": res,
        }
        sub_results.append(row)
        if outcome != "PASS":
            finding: dict[str, Any] = {
                "sub_goal_id": goal.sub_goal_id,
                "target_ref": goal.target_ref,
                "severity": "P0" if outcome == "FAIL" else "P1",
                "outcome": outcome,
                "reason": row["reason"] or outcome,
                "summary": f"{goal.title}: {row['reason'] or outcome}",
                "fingerprint": compute_defect_fingerprint(
                    pack_slug=running.pack_slug,
                    target_ref=goal.target_ref,
                    sub_goal_id=goal.sub_goal_id,
                    outcome=outcome,
                    reason=row["reason"] or outcome,
                ),
            }
            if outcome == "FAIL":
                ev_http_status = int(res.get("http_status") or 0)
                ev_headers = mapping_or_empty(res.get("response_headers"))
                ev_body = str(res.get("response_body") or "")
                frames = res.get("ws_frames")
                ev_ws = frames if isinstance(frames, list) else []
                refs = res.get("evidence_refs")
                ev_refs = [str(x) for x in refs] if isinstance(refs, list) else []
                # Also extract first failing network event if top-level fields are empty
                if not ev_http_status and network_events:
                    last_net = network_events[-1]
                    if isinstance(last_net, dict):
                        ev_http_status = int(last_net.get("status") or last_net.get("http_status") or 0)
                        if not ev_headers and isinstance(last_net.get("headers"), dict):
                            ev_headers = {str(k): str(v) for k, v in last_net["headers"].items()}
                        if not ev_body:
                            ev_body = str(last_net.get("body") or last_net.get("response_body") or "")
                rc_card = run_root_cause_drilldown(
                    case_id=goal.sub_goal_id,
                    title=goal.title,
                    failure_reason=row["reason"] or outcome,
                    http_status=ev_http_status,
                    response_headers={str(k): str(v) for k, v in ev_headers.items()},
                    response_body=ev_body,
                    ws_frames=ev_ws or ws_frames,
                    evidence_refs=ev_refs,
                    config_snapshot_fetcher=config_snapshot_fetcher,
                )
                finding["root_cause_card"] = rc_card.model_dump(mode="json")
                finding["root_cause"] = rc_card.root_cause_summary
                finding["fix_suggestion"] = rc_card.fix_suggestion
            findings.append(finding)

    running.state = "TRIAGE"
    outcomes = [r["outcome"] for r in sub_results]
    any_teardown_failed = any(r.get("teardown_verified") is False for r in sub_results)
    if "FAIL" in outcomes:
        verdict: ReleaseVerdict = "NO_GO"
    elif not outcomes or any(o != "PASS" for o in outcomes) or any_teardown_failed:
        verdict = "NEEDS_INFO"
    else:
        verdict = "GO"

    advisories: list[str] = []
    if self_heal_events:
        advisories.append(
            f"{len(self_heal_events)} selector(s) self-healed at runtime (SELF_HEALED_PENDING_REVIEW)"
        )
    if flaky_events:
        advisories.append(f"{len(flaky_events)} step(s) classified FLAKY after retry")
    if circuit_breaker is not None and circuit_breaker.is_open():
        advisories.append(f"Circuit breaker tripped: {circuit_breaker.tripped_reason}")

    resilience_summary: dict[str, Any] = {
        "self_heal_events": self_heal_events,
        "flaky_events": flaky_events,
        "circuit_breaker": circuit_breaker.snapshot() if circuit_breaker is not None else None,
        "review_required": bool(self_heal_events or flaky_events),
        "advisories": advisories,
    }

    report_body: dict[str, Any] = {
        "session_id": running.session_id,
        "pack_slug": running.pack_slug,
        "environment": running.environment,
        "plan_digest": running.plan_digest,
        "release_verdict": verdict,
        "summary": {
            "total_sub_goals": len(sub_results),
            "passed": sum(1 for o in outcomes if o == "PASS"),
            "failed": sum(1 for o in outcomes if o == "FAIL"),
            "blocked": sum(1 for o in outcomes if o == "BLOCKED"),
        },
        "findings": findings,
        "resilience": resilience_summary,
        "sub_goal_results": sub_results,
    }
    report_body["repro_pack"] = build_fullstack_repro_pack(
        report_body,
        target_url=env.web_url if env else "",
        network_events=network_events,
        console_errors=console_errors,
        ws_frames=ws_frames,
        self_heal_events=self_heal_events,
        flaky_events=flaky_events,
        circuit_breaker_state=resilience_summary["circuit_breaker"],
        existing_fingerprints=existing_fingerprints,
        known_secrets=known_secrets,
    )
    report_body["report_proof"] = stable_digest(report_body)
    running.report = report_body
    running.state = "REPORT"
    running.updated_at = datetime.now(UTC).isoformat()
    return running
