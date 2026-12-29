"""Unified Async AgentRuntime (M1): Planning, Human-in-the-Loop, SSE, Persistence & Crystallization.

Converges natural-language tasks, single-case eval runs, Pack v2 scenarios, declarative suites,
ReAct tool-use loops, and AST-audited Code-Act probes under one auditable runtime backed by
existing `qa_orchestration_sessions`, `qa_run_traces`, `qa_eval_revisions` and `qa_defect_ledger`.
"""

from __future__ import annotations

import logging

import asyncio
import hashlib
import mimetypes
import re
import time
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Lock
from typing import Any, Literal

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.models.qa_agent import QaAgentGeneratedCase
from app.models.qa_governance import QaEvalRevision, QaOrchestrationSessionRecord
from app.qa_agent import governance_store
from app.qa_agent.code_sandbox import RunTraceStep
from app.qa_agent.engine.events import (
    RunEventBroker,
    event_broker,
)
from app.qa_agent.engine.executors import build_default_executors
from app.qa_agent.engine.llm_brain import diagnose_root_cause_with_llm
from app.qa_agent.eval_revision import EvalCaseItem, EvalSuiteRevision
from app.qa_agent.orchestrator import (
    OrchestrationSession,
    SubGoalMode,
    SubGoalSpec,
    apply_clarifications,
)
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.repro_pack import compute_defect_fingerprint
from app.qa_agent.runner import default_artifacts_root
from app.qa_agent.schema import ProjectPackConfig, SuiteSpec
from app.services import ai_client

InterveneAction = Literal["pause", "resume", "cancel", "confirm", "clarify", "steer"]
_TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


def _case_fingerprint(pack_slug: str, case_id: str) -> str:
    return hashlib.sha256(f"{pack_slug}::{case_id}".encode()).hexdigest()


@dataclass
class _RunControl:
    pause_event: Event = field(default_factory=Event)
    cancel_event: Event = field(default_factory=Event)
    steering_queue: list[str] = field(default_factory=list)
    live_artifacts: dict[str, dict[str, Any]] = field(default_factory=dict)
    lock: Lock = field(default_factory=Lock)
    status: str = "QUEUED"

    def __post_init__(self) -> None:
        self.pause_event.set()


def _public_evidence(value: Any) -> Any:
    """Keep private storage locations out of run payloads, including nested reports and events."""
    if isinstance(value, dict):
        manifest = "path" in value and "id" in value and ("sha256" in value or "mime_type" in value)
        return {k: _public_evidence(v) for k, v in value.items() if not (manifest and k == "path")}
    if isinstance(value, (list, tuple)):
        return [_public_evidence(v) for v in value]
    return value


class AgentRuntime:
    """Thread-safe unified runtime coordinating planning, real execution, SSE & persistence."""

    def __init__(self, *, broker: RunEventBroker | None = None, max_workers: int = 4) -> None:
        self._broker = broker or event_broker
        self._lock = Lock()
        self._controls: dict[str, _RunControl] = {}
        self._executor = ThreadPoolExecutor(max_workers=max(1, int(max_workers)), thread_name_prefix="aiqe-run")

    @property
    def broker(self) -> RunEventBroker:
        return self._broker

    def _get_or_create_control(self, run_id: str) -> _RunControl:
        with self._lock:
            ctrl = self._controls.get(run_id)
            if ctrl is None:
                if len(self._controls) > 256:
                    stale_ids = [k for k, v in self._controls.items() if v.status in _TERMINAL_STATUSES][:128]
                    for sid in stale_ids:
                        self._controls.pop(sid, None)
                ctrl = _RunControl()
                self._controls[run_id] = ctrl
            return ctrl

    def is_terminal(self, run_id: str, *, db: Session | None = None) -> bool:
        with self._lock:
            ctrl = self._controls.get(run_id)
            if ctrl is not None and ctrl.status in _TERMINAL_STATUSES:
                return True
        if db is not None:
            row = db.execute(
                select(QaOrchestrationSessionRecord).where(
                    QaOrchestrationSessionRecord.session_id == run_id
                )
            ).scalar_one_or_none()
            if row is not None:
                js = row.session_json if isinstance(row.session_json, dict) else {}
                rt_status = str(js.get("runtime_status") or row.state or "")
                if rt_status in _TERMINAL_STATUSES or row.state in (*_TERMINAL_STATUSES, "REPORT"):
                    return True
        return False

    def reconcile_orphaned_runs(self, db: Session) -> int:
        """Mark stale `RUNNING` / `QUEUED` runs left behind by a prior process crash/restart as `FAILED`."""
        rows = list(
            db.execute(
                select(QaOrchestrationSessionRecord).where(
                    QaOrchestrationSessionRecord.mode == "unified_run",
                    QaOrchestrationSessionRecord.updated_at < datetime.now(UTC) - timedelta(minutes=30),
                    QaOrchestrationSessionRecord.state.in_(("RUNNING", "QUEUED", "EXECUTE"))
                )
            ).scalars().all()
        )
        reaped = 0
        with self._lock:
            live_ids = {k for k, v in self._controls.items() if v.status not in _TERMINAL_STATUSES}
        for r in rows:
            if r.session_id in live_ids:
                continue
            js = dict(r.session_json or {})
            if str(js.get("runtime_status") or r.state) in _TERMINAL_STATUSES:
                continue
            r.state = "FAILED"
            js["runtime_status"] = "FAILED"
            js["failure_reason"] = "WORKER_RESTARTED: 服务进程重启，未完成任务已安全回收"
            r.session_json = js
            reaped += 1
        if reaped:
            db.commit()
        return reaped

    def _resolve_pack(self, db: Session, project_id: int, pack_slug: str) -> ProjectPackConfig:
        from app.qa_agent import service as qa_service

        pack = qa_service.resolve_pack_for_project(db, project_id, pack_slug)
        if pack is None:
            raise APIException(
                code=404,
                msg=f"PACK_NOT_FOUND: 未找到项目配置包 {pack_slug}",
                http_status=404,
            )
        return pack

    def _build_sub_goals_from_eval_cases(
        self,
        db: Session,
        *,
        project_id: int,
        revision_id: str,
        case_ids: Sequence[str],
        client_targets: list[str],
    ) -> tuple[list[SubGoalSpec], str, str]:
        row = db.execute(
            select(QaEvalRevision).where(
                QaEvalRevision.id == revision_id,
                QaEvalRevision.project_id == int(project_id),
            )
        ).scalar_one_or_none()
        if row is None:
            raise APIException(
                code=404,
                msg=f"EVAL_REVISION_NOT_FOUND: 未找到评测集修订 {revision_id}",
                http_status=404,
            )
        rev = EvalSuiteRevision.model_validate(row.revision_json or {})
        wanted = set(case_ids)
        selected = [c for c in rev.cases if c.case_id in wanted and c.diff_status != "DEPRECATED"]
        if len(selected) != len(wanted) or not selected:
            raise APIException(code=400, msg="NO_MATCHING_CASES: 未找到可执行的目标用例", http_status=400)

        goals: list[SubGoalSpec] = []
        for idx, case in enumerate(selected, start=1):
            oracle = case.oracle if isinstance(case.oracle, dict) else {}
            hint = str(oracle.get("execution_hint") or oracle.get("verifiability") or "")
            mode: SubGoalMode
            planned = oracle.get("business_plan")
            reason = ""
            if hint == "business_check":
                mode = "business_check"
                target_ref = f"case:{case.case_id}"
                reason = oracle.get("block_reason") or ""
                if planned and not reason:
                    from app.qa_agent.business.contracts import FrozenPlan
                    from app.qa_agent.business.planning import _channels

                    frozen = FrozenPlan.model_validate(planned)
                    missing = _channels(oracle.get("instruction", ""), frozen.definition, client_targets)
                    reason = "、".join(missing)
            elif hint == "code_act":
                mode = "code_act_sandbox"
                target_ref = f"sandbox:{case.case_id}"
            else:
                mode = "react_subgoal"
                target_ref = f"case:{case.case_id}"
            steps_txt = "；".join(case.steps)
            excerpt = f"[{case.case_id}] {case.title}。步骤：{steps_txt}。预期：{oracle.get('expected_behavior', '')}"
            goals.append(
                SubGoalSpec(
                    sub_goal_id=f"SG-{idx:02d}",
                    title=f"[{case.case_id}] {case.title}"[:160],
                    mode=mode,
                    target_ref=target_ref,
                    risk_level="L0",
                    client_targets=list(client_targets or ["desktop_chromium"]),
                    step_budget=6,
                    required_roles=list(oracle.get("required_roles") or []),
                    instruction_excerpt=excerpt,
                    business_plan=planned if mode == 'business_check' else None,
                    block_reason=reason,
                )
            )
        return goals, rev.pack_slug, f"定向实测用例：{', '.join(c.case_id for c in selected[:5])}"

    def _emit_and_buffer(
        self,
        run_id: str,
        event_type: Any,
        payload: dict[str, Any],
        *,
        step_index: int | None = None,
    ) -> dict[str, Any]:
        ev = self._broker.publish(run_id, event_type, _public_evidence(payload), step_index=step_index)
        return ev.model_dump(mode="json")

    def _persist_session(
        self,
        db: Session,
        *,
        project_id: int,
        session: OrchestrationSession,
        status: str,
        version_id: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        payload = session.model_dump(mode="json")
        payload["runtime_status"] = status
        payload["events"] = self._broker.list_events(session.session_id)[-120:]
        if extra:
            payload.update(extra)
        if "planning_provenance" not in payload:
            existing_row = db.execute(
                select(QaOrchestrationSessionRecord.session_json).where(
                    QaOrchestrationSessionRecord.session_id == session.session_id
                )
            ).scalar_one_or_none()
            if isinstance(existing_row, dict) and isinstance(existing_row.get("planning_provenance"), dict):
                payload["planning_provenance"] = existing_row["planning_provenance"]
        governance_store.upsert_orchestration_session(
            db,
            project_id=project_id,
            session_dict=payload,
            version_id=version_id,
            mode="unified_run",
        )
        # Keep status column aligned with unified runtime status string
        row = db.execute(
            select(QaOrchestrationSessionRecord).where(
                QaOrchestrationSessionRecord.session_id == session.session_id
            )
        ).scalar_one_or_none()
        if row is not None:
            row.state = status
        db.flush()

    @staticmethod
    def _claim_active(db: Session, project_id: int, run_id: str, expected: str | None = None) -> bool:
        """Serialize short writes for this run, including cancellation across workers.

        The first write opens the outer transaction even on SQLite's legacy driver.
        A read inside an outermost SAVEPOINT could otherwise fail to upgrade its
        WAL snapshot, or commit a learning signal independently of the report.
        """
        record = QaOrchestrationSessionRecord
        stmt = update(record).where(
            record.project_id == project_id,
            record.session_id == run_id,
            record.state.not_in(_TERMINAL_STATUSES),
        )
        if expected is not None:
            stmt = stmt.where(record.state == expected)
        result = db.execute(stmt.values(state=record.state).execution_options(synchronize_session=False))
        return getattr(result, "rowcount", 0) == 1

    def _commit_terminal(
        self,
        db: Session,
        project_id: int,
        version_id: str | None,
        session: OrchestrationSession,
        ctrl: _RunControl,
        status: Literal["COMPLETED", "FAILED"],
        payload: dict[str, Any],
        extra: dict[str, Any] | None = None,
    ) -> None:
        run_id = session.session_id

        def persist(event: dict[str, Any]) -> None:
            events = [*self._broker.list_events(run_id)[-119:], event]
            self._persist_session(
                db, project_id=project_id, session=session, status=status, version_id=version_id,
                extra={**(extra or {}), "events": events},
            )
            db.commit()

        self._broker.publish(
            run_id, "run_completed" if status == "COMPLETED" else "run_failed",
            _public_evidence(payload), persist=persist,
        )
        ctrl.status = status

    def _write_back_case_result(
        self,
        db: Session,
        *,
        project_id: int,
        revision_id: str,
        case_id: str,
        run_id: str,
        status: str,
        observation: str,
        screenshot_ref: str = "",
        root_cause_card: dict[str, Any] | None = None,
        duration_ms: int = 0,
    ) -> dict[str, Any] | None:
        row = db.execute(
            select(QaEvalRevision).where(
                QaEvalRevision.id == revision_id,
                QaEvalRevision.project_id == int(project_id),
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        rev = EvalSuiteRevision.model_validate(row.revision_json or {})
        mapped_status = status if status in ("PASS", "FAIL", "BLOCKED") else "NEEDS_VERIFY"
        now_iso = _utcnow_iso()
        updated_case_dict: dict[str, Any] | None = None
        new_cases: list[EvalCaseItem] = []
        for c in rev.cases:
            if c.case_id == case_id:
                hist_entry = {
                    "executed_at": now_iso,
                    "status": mapped_status,
                    "evidence_source": "AUTO",
                    "duration_ms": duration_ms,
                    "observation": observation[:600],
                    "session_id": run_id,
                }
                updated = c.model_copy(
                    update={
                        "status": mapped_status,
                        "evidence_source": "AUTO",
                        "evidence_note": observation[:600],
                        "screenshot_ref": screenshot_ref or c.screenshot_ref,
                        "root_cause_card": root_cause_card,
                        "execution_history": [*c.execution_history, hist_entry][-20:],
                    }
                )
                updated_case_dict = updated.model_dump(mode="json")
                new_cases.append(updated)
            else:
                new_cases.append(c)
        if updated_case_dict is None:
            return None
        updated_rev = rev.model_copy(update={"cases": new_cases})
        sealed = updated_rev.model_copy(
            update={"revision_proof": stable_digest(updated_rev.model_dump(mode="json", exclude={"revision_proof"}))}
        )
        row.revision_json = sealed.model_dump(mode="json")
        row.updated_at = datetime.now(UTC)
        db.flush()
        return updated_case_dict

    def _run_sub_goals_and_finalize(
        self,
        db: Session,
        *,
        project_id: int,
        user_id: int,
        pack: ProjectPackConfig,
        session: OrchestrationSession,
        ctrl: _RunControl,
        version_id: str | None = None,
        revision_id: str | None = None,
        case_ids: Sequence[str] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        http_client_factory: Callable[[int], httpx.Client] | None = None,
        browser_visitor: Callable[..., dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        run_id = session.session_id
        ctrl.status = "RUNNING"
        self._persist_session(
            db,
            project_id=project_id,
            session=session,
            status="RUNNING",
            version_id=version_id,
            extra={"revision_id": revision_id or session.revision_id, "attachments": attachments or session.attachments},
        )
        # Never hold a SQLite writer lock while waiting for a browser, model or user.
        db.commit()

        active_step_idx: list[int | None] = [None]

        def _on_exec_event(ev_type: str, ev_payload: dict[str, Any]) -> None:
            manifest = ev_payload.pop("_artifact", None)
            if isinstance(manifest, dict) and manifest.get("id"):
                with ctrl.lock:
                    ctrl.live_artifacts[str(manifest["id"])] = manifest
            self._emit_and_buffer(run_id, ev_type, ev_payload, step_index=active_step_idx[0])

        executors = build_default_executors(
            db,
            project_id,
            user_id,
            run_id=run_id,
            pack=pack,
            environment=session.environment,
            on_event=_on_exec_event,
            http_client_factory=http_client_factory,
            browser_visitor=browser_visitor,
        )

        sub_results: list[dict[str, Any]] = []
        findings: list[dict[str, Any]] = []
        artifacts: list[dict[str, Any]] = []
        trace_steps: list[RunTraceStep] = []

        def cancelled() -> dict[str, Any]:
            # The intervening request owns the durable cancellation and its
            # event. Do not overwrite that history with the worker's stale copy.
            db.rollback()
            ctrl.status = "CANCELLED"
            session.state = "CANCELLED"
            return self._build_run_response(session, "CANCELLED", artifacts, sub_results, findings)

        for idx, goal in enumerate(session.sub_goals):
            active_step_idx[0] = idx
            if ctrl.cancel_event.is_set():
                return cancelled()
            while not ctrl.pause_event.is_set():
                if ctrl.cancel_event.is_set():
                    return cancelled()
                time.sleep(0.05)

            # Drain mid-run steering instructions
            with ctrl.lock:
                if ctrl.steering_queue:
                    steer_txt = "；".join(ctrl.steering_queue)
                    ctrl.steering_queue.clear()
                    goal = goal.model_copy(
                        update={"instruction_excerpt": f"{goal.instruction_excerpt} | 用户补充指引：{steer_txt}"[:400]}
                    )

            self._emit_and_buffer(
                run_id,
                "step_started",
                {
                    "sub_goal_id": goal.sub_goal_id,
                    "title": goal.title,
                    "mode": goal.mode,
                    "target_ref": goal.target_ref,
                    "risk_level": goal.risk_level,
                },
                step_index=idx,
            )

            t0 = time.perf_counter()
            try:
                if goal.mode == "business_check":
                    from app.qa_agent.business.execution import blocked, run_business
                    from app.qa_agent.engine.knowledge_scope import KnowledgeScope

                    scope = KnowledgeScope(project_id, pack.slug, version_id, session.environment)
                    if goal.block_reason:
                        res = blocked(goal.block_reason)
                    elif (goal.business_plan or {}).get("origin") == "journey":
                        from app.qa_agent.business.journey_runner import run_journey
                        res = run_journey(db, scope, session, goal.business_plan, ctrl.cancel_event.is_set)
                    else:
                        res = run_business(
                            db, pack, scope, run_id, goal.business_plan or {}, http_client_factory=http_client_factory,
                            cancelled=ctrl.cancel_event.is_set,
                            progress=lambda event, index=idx: self._emit_and_buffer(
                                run_id, "thought", {"thought": f"读取 {event['source']} · {event['path']}"}, step_index=index
                            ),
                        )
                elif goal.mode == "pack_v2_scenario":
                    targets_to_run = list(goal.client_targets) if goal.client_targets else ["desktop_chromium"]
                    per_client_res: list[dict[str, Any]] = []
                    for tc in targets_to_run:
                        if ctrl.cancel_event.is_set():
                            break
                        per_client_res.append(
                            asyncio.run(
                                executors["scenario_executor"].execute(
                                    pack,
                                    goal.target_ref,
                                    batch_hash=session.plan_digest or stable_digest([run_id, goal.target_ref, tc]),
                                    client_target=tc,
                                    human_confirmed=True,
                                )
                            )
                        )
                    if len(per_client_res) == 1:
                        res = per_client_res[0]
                    else:
                        outs = [str(r.get("outcome") or "BLOCKED") for r in per_client_res]
                        agg_out = "FAIL" if "FAIL" in outs else ("BLOCKED" if "BLOCKED" in outs else "PASS")
                        merged_steps = [st for r in per_client_res for st in (r.get("steps") or [])]
                        reasons = [f"[{tc}] {r.get('reason') or r.get('outcome')}" for tc, r in zip(targets_to_run, per_client_res, strict=False)]
                        res = {
                            "outcome": agg_out,
                            "reason": "；".join(reasons)[:400],
                            "teardown_verified": all(bool(r.get("teardown_verified", True)) for r in per_client_res),
                            "steps": merged_steps,
                        }
                elif goal.mode == "declarative_suite":
                    res = asyncio.run(executors["suite_runner"](pack, goal))
                elif goal.mode == "code_act_sandbox":
                    res = asyncio.run(executors["sandbox_runner"](pack, goal))
                else:
                    targets = list(dict.fromkeys(goal.client_targets or ["desktop_chromium"]))
                    runs = []
                    for position, target in enumerate(targets):
                        if ctrl.cancel_event.is_set():
                            break
                        scoped_goal = goal.model_copy(update={
                            "client_targets": [target],
                            "sub_goal_id": goal.sub_goal_id if len(targets) == 1 else f"{goal.sub_goal_id}-{position}",
                        })
                        runs.append(asyncio.run(executors["react_runner"](pack, scoped_goal)))
                    if len(targets) == 1 and runs:
                        res = runs[0]
                    else:
                        outcomes = [item.get("outcome") for item in runs]
                        all_passed = len(runs) == len(targets) and all(o == "PASS" for o in outcomes)
                        res = {
                            "outcome": "FAIL" if "FAIL" in outcomes else ("PASS" if all_passed else "BLOCKED"),
                            "reason": "；".join(f"[{t}] {item.get('reason') or item.get('outcome')}"
                                                for t, item in zip(targets, runs, strict=False)),
                            "teardown_verified": all(item.get("teardown_verified") for item in runs),
                            "assertions": [
                                {**a, "label": f"[{t}] {a.get('label', '')}"}
                                for t, item in zip(targets, runs, strict=False) for a in item.get("assertions", [])
                            ],
                            **{key: [entry for item in runs for entry in item.get(key, [])]
                               for key in ("react_trace", "artifacts", "evidence_refs")},
                        }
            except Exception as exc:
                res = {"outcome": "BLOCKED", "reason": f"EXECUTOR_ERROR:{type(exc).__name__}", "teardown_verified": False}

            # An API request may cancel during remote IO. Serialize business
            # findings and trace writes only after the collector has returned.
            if ctrl.cancel_event.is_set():
                return cancelled()
            if goal.mode == "business_check":
                if not self._claim_active(db, project_id, run_id):
                    return cancelled()
            elif db.scalar(select(QaOrchestrationSessionRecord.state).where(
                QaOrchestrationSessionRecord.session_id == run_id,
                QaOrchestrationSessionRecord.project_id == project_id,
            )) == "CANCELLED":
                return cancelled()

            duration_ms = int(res.get("duration_ms") or (time.perf_counter() - t0) * 1000)
            outcome = str(res.get("outcome") or "BLOCKED")
            if outcome not in ("PASS", "FAIL", "BLOCKED"):
                outcome = "BLOCKED"
            reason = str(res.get("reason") or "")
            if outcome == "PASS" and any(a.get("passed") is False or a.get("status") == "FAIL"
                                         for a in res.get("assertions") or []):
                outcome, reason = "FAIL", "ASSERTION_FAILED"
            if outcome == "PASS" and not res.get("teardown_verified", not goal.requires_teardown):
                outcome, reason = "BLOCKED", "TEARDOWN_NOT_VERIFIED"
            step_arts = list(res.get("artifacts") or [])
            for st_row in res.get("steps") or []:
                ev = st_row["evidence"] if isinstance(st_row, dict) and isinstance(st_row.get("evidence"), dict) else {}
                step_arts.extend(list(ev.get("artifacts") or []))
            artifacts.extend(step_arts)
            with ctrl.lock:
                ctrl.live_artifacts.update({str(a["id"]): a for a in step_arts if a.get("id")})
            screenshot_ref = str(res.get("screenshot_path") or "")
            if not screenshot_ref:
                first_img = next((a for a in step_arts if str(a.get("mime_type") or "").startswith("image/")), None)
                if first_img is not None:
                    screenshot_ref = str(first_img.get("id") or "")

            rc_card_dict: dict[str, Any] | None = None
            if goal.mode == "business_check" and res.get("business_result"):
                from app.qa_agent.business.findings import reconcile
                for finding in reconcile(db, scope, run_id, goal, res["business_result"]):
                    findings.append(finding)
                    self._emit_and_buffer(run_id, "defect_created", finding, step_index=idx)
            if outcome == "FAIL" and goal.mode != "business_check":
                from app.qa_agent.engine.knowledge_hub import classify_env_blocker

                http_st = int(res.get("http_status") or 0)
                pre_blocker, pre_msg = classify_env_blocker(reason, "", http_st)
                if pre_blocker:
                    outcome = "BLOCKED"
                    reason = pre_msg
                else:
                    rc_card = diagnose_root_cause_with_llm(
                        db,
                        project_id,
                        case_id=goal.sub_goal_id,
                        title=goal.title,
                        failure_reason=reason or "step_failed",
                        pack_slug=pack.slug,
                        http_status=http_st,
                        response_headers=res["response_headers"] if isinstance(res.get("response_headers"), dict) else None,
                        response_body=str(res.get("response_body") or ""),
                        console_errors=list(res.get("console_errors") or ()) if isinstance(res.get("console_errors"), list) else (),
                        evidence_refs=list(res.get("evidence_refs") or ()),
                    )
                    rc_card_dict = rc_card.model_dump(mode="json")
                    post_blocker, post_msg = classify_env_blocker(reason, rc_card.root_cause_summary, http_st)
                    if post_blocker:
                        outcome = "BLOCKED"
                        reason = post_msg
                    else:
                        fp = compute_defect_fingerprint(
                            pack_slug=pack.slug,
                            target_ref=goal.target_ref,
                            sub_goal_id=goal.sub_goal_id,
                            outcome="FAIL",
                            reason=reason or "step_failed",
                        )
                        if revision_id and goal.target_ref.startswith("case:"):
                            fp = _case_fingerprint(pack.slug, goal.target_ref.removeprefix("case:"))
                        governance_store.upsert_defect_ledger_entry(
                            db,
                            project_id=project_id,
                            pack_slug=pack.slug,
                            fingerprint=fp,
                            title=goal.title[:260],
                            severity=rc_card.severity,
                            version_id=version_id,
                            root_cause=rc_card.root_cause_summary,
                            fix_suggestion=rc_card.fix_suggestion,
                            repro_pack={"run_id": run_id, "sub_goal_id": goal.sub_goal_id, "reason": reason},
                            status="OPEN",
                        )
                        finding = {
                            "fingerprint": fp,
                            "sub_goal_id": goal.sub_goal_id,
                            "title": goal.title,
                            "severity": rc_card.severity,
                            "reason": reason,
                            "root_cause": rc_card.root_cause_summary,
                            "fix_suggestion": rc_card.fix_suggestion,
                            "root_cause_card": rc_card_dict,
                        }
                        findings.append(finding)
                        self._emit_and_buffer(run_id, "defect_created", finding, step_index=idx)

            row_result = {
                "sub_goal_id": goal.sub_goal_id,
                "title": goal.title,
                "mode": goal.mode,
                "target_ref": goal.target_ref,
                "risk_level": goal.risk_level,
                "client_targets": list(goal.client_targets),
                "outcome": outcome,
                "reason": reason,
                "teardown_verified": bool(res.get("teardown_verified", True)),
                "duration_ms": duration_ms,
                "evidence": {
                    k: v
                    for k, v in res.items()
                    if k in ("summary", "stdout", "stderr", "react_trace", "evidence_refs", "screenshot_path", "business_result")
                },
            }
            sub_results.append(row_result)

            step_assertions = list(res.get("assertions") or ())
            trace_step = RunTraceStep(
                step_index=idx,
                step_id=goal.sub_goal_id,
                status=outcome,  # type: ignore[arg-type]
                thought=f"执行 {goal.title}（引擎={goal.mode}）",
                action={"mode": goal.mode, "target_ref": goal.target_ref, "client_targets": list(goal.client_targets)},
                observation={"outcome": outcome, "reason": reason[:400], "evidence_refs": list(res.get("evidence_refs") or ())[:10]},
                assertions=step_assertions,
                screenshot_ref=screenshot_ref,
                duration_ms=duration_ms,
            )
            trace_steps.append(trace_step)
            governance_store.append_run_traces(db, project_id=project_id, session_id=run_id, steps=[trace_step])

            self._emit_and_buffer(
                run_id,
                "step_finished",
                {
                    "sub_goal_id": goal.sub_goal_id,
                    "title": goal.title,
                    "outcome": outcome,
                    "reason": reason[:300],
                    "duration_ms": duration_ms,
                    "screenshot_ref": screenshot_ref,
                    "assertions": step_assertions,
                },
                step_index=idx,
            )

            # Write back to linked eval revision case when running targeted case(s)
            if revision_id:
                linked_cid = ""
                if goal.target_ref.startswith("case:"):
                    linked_cid = goal.target_ref.removeprefix("case:")
                elif goal.target_ref.startswith("sandbox:") and goal.target_ref.removeprefix("sandbox:") in (case_ids or ()):
                    linked_cid = goal.target_ref.removeprefix("sandbox:")
                if linked_cid:
                    updated_case = self._write_back_case_result(
                        db,
                        project_id=project_id,
                        revision_id=revision_id,
                        case_id=linked_cid,
                        run_id=run_id,
                        status=outcome,
                        observation=reason or f"Agent 实测结果：{outcome}",
                        screenshot_ref=screenshot_ref,
                        root_cause_card=rc_card_dict,
                        duration_ms=duration_ms,
                    )
                    if updated_case is not None:
                        self._emit_and_buffer(
                            run_id,
                            "case_updated",
                            {"revision_id": revision_id, "case_id": linked_cid, "status": updated_case["status"]},
                            step_index=idx,
                        )
            db.commit()

        active_step_idx[0] = None
        passed_cnt = sum(1 for r in sub_results if r["outcome"] == "PASS")
        failed_cnt = sum(1 for r in sub_results if r["outcome"] == "FAIL")
        blocked_cnt = sum(1 for r in sub_results if r["outcome"] == "BLOCKED")
        teardown_all_ok = all(bool(r.get("teardown_verified", True)) for r in sub_results)
        verdict = (
            "NO_GO"
            if failed_cnt > 0
            else ("NEEDS_INFO" if (blocked_cnt > 0 or not sub_results or not teardown_all_ok) else "GO")
        )

        report: dict[str, Any] = {
            "session_id": run_id,
            "run_id": run_id,
            "pack_slug": pack.slug,
            "environment": session.environment,
            "release_verdict": verdict,
            "summary": {
                "total_sub_goals": len(sub_results),
                "passed": passed_cnt,
                "failed": failed_cnt,
                "blocked": blocked_cnt,
            },
            "findings": findings,
            "sub_goal_results": sub_results,
            "artifacts": artifacts,
        }
        from app.qa_agent.business.learning import observe

        if not self._claim_active(db, project_id, run_id):
            db.rollback()
            row = self._load_session_row(db, project_id, run_id)
            ctrl.status = row.state
            if row.state == "CANCELLED":
                session.state = "CANCELLED"
            return self._build_run_response(session, row.state, artifacts, sub_results, findings)
        report["learning"] = observe(db, project_id, version_id, session, report)
        report["report_proof"] = stable_digest(report)
        session.report = report
        session.state = "REPORT"
        final_status = "COMPLETED"
        self._commit_terminal(
            db, project_id, version_id, session, ctrl, "COMPLETED",
            {"status": final_status, "release_verdict": verdict,
             "summary": report["summary"], "findings_count": len(findings)},
            {"revision_id": revision_id, "artifacts": artifacts},
        )
        return self._build_run_response(session, final_status, artifacts, sub_results, findings)

    @staticmethod
    def _build_run_response(
        session: OrchestrationSession,
        status: str,
        artifacts: list[dict[str, Any]],
        sub_results: list[dict[str, Any]],
        findings: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return _public_evidence({
            "run_id": session.session_id,
            "session_id": session.session_id,
            "pack_slug": session.pack_slug,
            "environment": session.environment,
            "instruction": session.instruction,
            "status": status,
            "state": session.state,
            "plan_digest": session.plan_digest,
            "stream_url": f"/api/v1/qa-agent/v2/runs/{session.session_id}/events",
            "sub_goals": [g.model_dump(mode="json") for g in session.sub_goals],
            "clarifications": [c.model_dump(mode="json") for c in session.clarifications],
            "sub_goal_results": sub_results,
            "findings": findings,
            "artifacts": artifacts,
            "report": session.report,
        })

    def start_run(
        self,
        db: Session,
        *,
        project_id: int,
        user_id: int = 0,
        pack_slug: str,
        instruction: str = "",
        version_id: str | None = None,
        revision_id: str | None = None,
        case_ids: Sequence[str] | None = None,
        environment: str = "test",
        client_targets: list[str] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        parent_run_id: str | None = None,
        sync_mode: bool = False,
        http_client_factory: Callable[[int], httpx.Client] | None = None,
        browser_visitor: Callable[..., dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        from app.qa_agent.engine.knowledge_scope import assert_version
        from app.qa_agent.engine.request_context import bind_request, prepare_attachments

        pack = self._resolve_pack(db, project_id, pack_slug)
        assert_version(db, project_id, pack_slug, version_id)
        attachments = prepare_attachments(attachments)
        instruction, context = bind_request(
            db, project_id=project_id, user_id=user_id, pack_slug=pack_slug, environment=environment,
            version_id=version_id, instruction=instruction, attachments=attachments, parent_run_id=parent_run_id,
        )
        run_id = f"run-{uuid.uuid4().hex[:12]}"
        ctrl = self._get_or_create_control(run_id)
        targets = list(client_targets or ["desktop_chromium"])

        planning_provenance: dict[str, Any] | None = None
        if revision_id and case_ids:
            sub_goals, rev_slug, derived_inst = self._build_sub_goals_from_eval_cases(
                db,
                project_id=project_id,
                revision_id=revision_id,
                case_ids=case_ids,
                client_targets=targets,
            )
            rev_row = db.get(QaEvalRevision, revision_id)
            if (rev_slug and rev_slug != pack.slug) or not rev_row or rev_row.pack_slug != pack.slug or (
                    rev_row.version_id and rev_row.version_id != version_id):
                raise APIException(code=409, msg="评测修订与配置包或目标版本不一致", http_status=409)
            for goal in sub_goals:
                goal.original_instruction = "\n".join(v for v in (instruction, goal.instruction_excerpt) if v)
            eff_inst = (instruction or derived_inst).strip()
            session = OrchestrationSession(
                session_id=run_id,
                pack_slug=pack.slug,
                instruction=eff_inst,
                environment=environment,
                state="PLAN_FROZEN",
                risk_level="L0",
                client_targets=targets,
                sub_goals=sub_goals,
                plan_digest=stable_digest([run_id, pack.slug, [g.sub_goal_id for g in sub_goals]]),
            )
            planning_provenance = {"mode": "CASE_TARGETED", "model_used": "", "degraded_reason": "", "rationale": "定向执行评测集用例", "knowledge_hits": [], "matched_endpoints_count": 0, "stats": {}}
            if len(sub_goals) == 1 and sub_goals[0].mode == "business_check":
                oracle = next(c["oracle"] for c in rev_row.revision_json["cases"] if c["case_id"] in case_ids)
                planning_provenance["business_binding"] = oracle.get("business_binding") or {}
                planning_provenance["mode"] = "BUSINESS_CHECK"
            for goal in sub_goals:
                if goal.mode == "business_check" and instruction.strip():
                    goal.block_reason = "定向业务检查不能附加未冻结指令，请将新要求提交为独立任务"
        else:
            clean_inst = (instruction or "").strip()
            if len(clean_inst) < 2:
                raise APIException(code=400, msg="INSTRUCTION_REQUIRED: 请输入测试指令或选择目标用例", http_status=400)
            try:
                from app.qa_agent.engine.llm_brain import plan_mission_with_knowledge

                session, planning_provenance = plan_mission_with_knowledge(
                    db,
                    project_id,
                    pack=pack,
                    instruction=clean_inst,
                    environment=environment,
                    client_targets=targets,
                    session_id=run_id,
                    version_id=version_id,
                    request_context=context,
                )
            except ValueError as exc:
                raise APIException(code=400, msg=str(exc), http_status=400) from exc

        from app.qa_agent.engine.flywheel import load_effective_knowledge_rules

        from app.qa_agent.orchestrator import _compute_plan_digest

        session.planning_provenance = planning_provenance or {}
        session.request_context = context
        session.attachments = attachments
        session.revision_id = revision_id
        session.case_ids = list(case_ids or [])
        for goal in session.sub_goals:
            goal.version_id = version_id
            goal.original_instruction = goal.original_instruction or session.instruction
        session.plan_digest = _compute_plan_digest(session)

        flywheel_rules = [
            r
            for r in load_effective_knowledge_rules(db, project_id=project_id, pack_slug=pack.slug, pack=pack,
                                                   max_rules=None, version_id=version_id, environment=environment)
            if r.get("source") in ("feedback_flywheel", "approved_heal")
        ]
        self._emit_and_buffer(
            run_id,
            "run_started",
            {
                "run_id": run_id,
                "pack_slug": pack.slug,
                "environment": environment,
                "instruction": session.instruction,
                "client_targets": targets,
                "flywheel_rules_count": len(flywheel_rules),
                "planning_provenance": planning_provenance,
            },
        )
        self._emit_and_buffer(
            run_id,
            "plan_ready",
            {
                "state": session.state,
                "risk_level": session.risk_level,
                "plan_digest": session.plan_digest,
                "sub_goals": [g.model_dump(mode="json") for g in session.sub_goals],
                "planning_provenance": planning_provenance,
            },
        )

        # Pause cleanly on any blocking clarification or L2 confirmation gate
        if session.state == "CLARIFY":
            is_l2_or_prod = any(
                q.question_id in ("prod_write_blocked", "confirm_prod_canary", "confirm_stateful_scope")
                for q in session.clarifications
                if q.blocking
            )
            gate_status = "AWAITING_CONFIRM" if is_l2_or_prod else "AWAITING_CLARIFICATION"
            gate_event = "confirm_required" if is_l2_or_prod else "clarification_required"
            ctrl.status = gate_status
            self._emit_and_buffer(
                run_id,
                gate_event,
                {
                    "status": gate_status,
                    "clarifications": [q.model_dump(mode="json") for q in session.clarifications],
                },
            )
            self._persist_session(
                db,
                project_id=project_id,
                session=session,
                status=gate_status,
                version_id=version_id,
                extra={"revision_id": revision_id, "case_ids": list(case_ids or ()), "attachments": list(attachments or ()), "planning_provenance": planning_provenance},
            )
            db.commit()
            return self._build_run_response(session, gate_status, [], [], [])

        if sync_mode:
            return self._run_sub_goals_and_finalize(
                db,
                project_id=project_id,
                user_id=user_id,
                pack=pack,
                session=session,
                ctrl=ctrl,
                version_id=version_id,
                revision_id=revision_id,
                case_ids=case_ids,
                attachments=attachments,
                http_client_factory=http_client_factory,
                browser_visitor=browser_visitor,
            )

        # Async execution on background worker thread with dedicated SQLAlchemy session
        ctrl.status = "QUEUED"
        self._persist_session(
            db,
            project_id=project_id,
            session=session,
            status="QUEUED",
            version_id=version_id,
            extra={"revision_id": revision_id, "case_ids": list(case_ids or ()), "attachments": list(attachments or ()), "planning_provenance": planning_provenance},
        )
        db.commit()

        self._submit_background_execution(
            project_id=project_id,
            user_id=user_id,
            pack=pack,
            session=session,
            ctrl=ctrl,
            version_id=version_id,
            revision_id=revision_id,
            case_ids=case_ids,
            attachments=attachments,
            http_client_factory=http_client_factory,
            browser_visitor=browser_visitor,
        )
        return self._build_run_response(session, "QUEUED", [], [], [])

    def _submit_background_execution(
        self,
        *,
        project_id: int,
        user_id: int,
        pack: ProjectPackConfig,
        session: OrchestrationSession,
        ctrl: _RunControl,
        version_id: str | None = None,
        revision_id: str | None = None,
        case_ids: Sequence[str] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        http_client_factory: Callable[[int], httpx.Client] | None = None,
        browser_visitor: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        run_id = session.session_id

        def _worker() -> None:
            from app.core.db import SessionLocal

            wdb = SessionLocal()
            try:
                if not self._claim_active(wdb, project_id, run_id):
                    wdb.rollback()
                    return
                self._run_sub_goals_and_finalize(
                    wdb,
                    project_id=project_id,
                    user_id=user_id,
                    pack=pack,
                    session=session,
                    ctrl=ctrl,
                    version_id=version_id,
                    revision_id=revision_id,
                    case_ids=case_ids,
                    attachments=attachments,
                    http_client_factory=http_client_factory,
                    browser_visitor=browser_visitor,
                )
            except Exception as exc:
                wdb.rollback()
                # A failed transaction may contain SQL and bound values. Never
                # expose it or the uncommitted verdict in events or history.
                failure = {"error": f"任务未能正常结束，请复核步骤并重试（{type(exc).__name__}）"}
                session.report = None
                session.state = "TRIAGE"
                try:
                    if self._claim_active(wdb, project_id, run_id):
                        self._commit_terminal(wdb, project_id, version_id, session, ctrl, "FAILED", failure)
                except Exception as terminal_error:
                    wdb.rollback()
                    ctrl.status = "FAILED"
                    self._emit_and_buffer(run_id, "run_failed", failure)
                    logging.getLogger(__name__).warning(
                        "Failed to persist terminal run state: %s", type(terminal_error).__name__
                    )
            finally:
                wdb.close()

        self._executor.submit(_worker)

    def _load_session_row(self, db: Session, project_id: int, run_id: str) -> QaOrchestrationSessionRecord:
        row = db.execute(
            select(QaOrchestrationSessionRecord).where(
                QaOrchestrationSessionRecord.session_id == run_id,
                QaOrchestrationSessionRecord.project_id == int(project_id),
            )
        ).scalar_one_or_none()
        if row is None:
            raise APIException(code=404, msg=f"RUN_NOT_FOUND: 未找到任务 {run_id}", http_status=404)
        return row

    def intervene(
        self,
        db: Session,
        *,
        project_id: int,
        user_id: int = 0,
        run_id: str,
        action: InterveneAction,
        payload: dict[str, Any] | None = None,
        sync_mode: bool = False,
        http_client_factory: Callable[[int], httpx.Client] | None = None,
        browser_visitor: Callable[..., dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        row = self._load_session_row(db, project_id, run_id)
        data = dict(row.session_json or {})
        ctrl = self._get_or_create_control(run_id)
        body = dict(payload or {})

        if row.state in _TERMINAL_STATUSES:
            raise APIException(code=409, msg="RUN_TERMINAL: 任务已结束", http_status=409)

        if action in ("confirm", "clarify") and row.state not in ("AWAITING_CLARIFICATION", "AWAITING_CONFIRM"):
            raise APIException(code=409, msg="任务当前不需要补充或确认", http_status=409)
        if not self._claim_active(db, project_id, run_id, row.state):
            db.rollback()
            raise APIException(code=409, msg="RUN_CHANGED: 任务状态已变化，请刷新后重试", http_status=409)

        if action == "pause":
            ctrl.pause_event.clear()
            ctrl.status = "PAUSED"
            row.state = "PAUSED"
            data["runtime_status"] = "PAUSED"
            row.session_json = dict(data)
            self._emit_and_buffer(run_id, "run_paused", {"reason": str(body.get("reason") or "用户暂停")})
            db.commit()
            return {"run_id": run_id, "status": "PAUSED", "action": action}

        if action == "resume":
            ctrl.pause_event.set()
            ctrl.status = "RUNNING"
            row.state = "RUNNING"
            data["runtime_status"] = "RUNNING"
            row.session_json = dict(data)
            self._emit_and_buffer(run_id, "run_resumed", {"reason": "用户恢复执行"})
            db.commit()
            return {"run_id": run_id, "status": "RUNNING", "action": action}

        if action == "cancel":
            def persist_cancel(event: dict[str, Any]) -> None:
                row.state = "CANCELLED"
                data.update(state="CANCELLED", runtime_status="CANCELLED",
                            events=[*self._broker.list_events(run_id)[-119:], event])
                row.session_json = data
                db.commit()

            self._broker.publish(
                run_id, "run_cancelled", {"reason": str(body.get("reason") or "用户手动终止")}, persist=persist_cancel,
            )
            ctrl.cancel_event.set()
            ctrl.pause_event.set()
            ctrl.status = "CANCELLED"
            return {"run_id": run_id, "status": "CANCELLED", "action": action}

        if action == "steer":
            instruction = str(body.get("instruction") or body.get("message") or "").strip()
            if not instruction:
                raise APIException(code=400, msg="STEER_TEXT_REQUIRED: 插话纠偏内容不能为空", http_status=400)
            with ctrl.lock:
                ctrl.steering_queue.append(instruction[:500])
            self._emit_and_buffer(run_id, "thought", {"thought": f"收到用户插话纠偏：{instruction[:240]}", "source": "user_steer"})
            db.commit()
            return {"run_id": run_id, "status": ctrl.status, "action": action, "queued": instruction[:500]}

        if action in ("confirm", "clarify"):
            answers = body["answers"] if isinstance(body.get("answers"), dict) else dict(body)
            clean_data = {k: v for k, v in data.items() if k in OrchestrationSession.model_fields}
            if clean_data.get("state") not in ("UNDERSTAND", "CLARIFY", "PLAN_FROZEN", "EXECUTE", "TRIAGE", "REPORT", "CANCELLED"):
                clean_data["state"] = "CLARIFY"
            session = OrchestrationSession.model_validate(clean_data)
            if any((goal.business_plan or {}).get("origin") == "journey" for goal in session.sub_goals):
                if session.request_context.get("user_id") != user_id:
                    raise APIException(code=403, msg="请由任务发起人确认流程", http_status=403)
                if answers != {"confirm_stateful_scope": "confirm_execute"}:
                    raise APIException(code=422, msg="请明确确认受控操作范围或取消任务", http_status=422)
            # Map generic confirm=True cleanly onto any unresolved blocking questions
            if action == "confirm" and not any(q.question_id in answers for q in session.clarifications if q.blocking and not q.resolved):
                for q in session.clarifications:
                    if q.blocking and not q.resolved:
                        answers[q.question_id] = q.options[0] if q.options else True
            pack = self._resolve_pack(db, project_id, session.pack_slug)
            if any(q.question_id.startswith("business_") for q in session.clarifications):
                from app.qa_agent.business.planning import apply_decision, decide
                from app.qa_agent.engine.knowledge_scope import KnowledgeScope

                if session.request_context.get("user_id") != user_id:
                    raise APIException(code=403, msg="请由发起用户补充对象或规则", http_status=403)
                for question in session.clarifications:
                    key = question.question_id
                    if action != "clarify" or not isinstance(answers.get(key), str) or not answers[key].strip():
                        raise APIException(code=422, msg="请明确选择适用规则或提供业务编号", http_status=422)
                    name = "chosen_rule" if key == "business_rule" else "chosen_subject"
                    session.request_context[name] = answers[key].strip()
                decision = decide(db, pack, KnowledgeScope(project_id, pack.slug, row.version_id, session.environment),
                                  session.instruction, targets=session.client_targets, context=session.request_context)
                if not decision:
                    raise APIException(code=409, msg="原规则已变化，请重新发起任务", http_status=409)
                apply_decision(session, decision, session.planning_provenance)
                updated = session
            else:
                updated = apply_clarifications(pack, session, answers)
            if updated.state == "CLARIFY":
                ctrl.status = "AWAITING_CLARIFICATION"
                self._persist_session(
                    db,
                    project_id=project_id,
                    session=updated,
                    status="AWAITING_CLARIFICATION",
                    version_id=row.version_id,
                )
                db.commit()
                return self._build_run_response(updated, "AWAITING_CLARIFICATION", [], [], [])

            self._emit_and_buffer(run_id, "run_resumed", {"action": action, "answers": answers})
            rev_id = data.get("revision_id")
            case_ids = data["case_ids"] if isinstance(data.get("case_ids"), list) else None
            if sync_mode:
                return self._run_sub_goals_and_finalize(
                    db,
                    project_id=project_id,
                    user_id=user_id,
                    pack=pack,
                    session=updated,
                    ctrl=ctrl,
                    version_id=row.version_id,
                    revision_id=rev_id,
                    case_ids=case_ids,
                    http_client_factory=http_client_factory,
                    browser_visitor=browser_visitor,
                )
            ctrl.status = "RUNNING"
            self._persist_session(db, project_id=project_id, session=updated, status="RUNNING", version_id=row.version_id)
            db.commit()
            self._submit_background_execution(
                project_id=project_id,
                user_id=user_id,
                pack=pack,
                session=updated,
                ctrl=ctrl,
                version_id=row.version_id,
                revision_id=rev_id,
                case_ids=case_ids,
                http_client_factory=http_client_factory,
                browser_visitor=browser_visitor,
            )
            return self._build_run_response(updated, "RUNNING", [], [], [])

        raise APIException(code=400, msg=f"INVALID_ACTION: {action}", http_status=400)

    def list_runs(
        self,
        db: Session,
        *,
        project_id: int,
        pack_slug: str | None = None,
        version_id: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        stmt = select(QaOrchestrationSessionRecord).where(
            QaOrchestrationSessionRecord.project_id == int(project_id)
        )
        if pack_slug:
            stmt = stmt.where(QaOrchestrationSessionRecord.pack_slug == pack_slug)
        if version_id:
            stmt = stmt.where(QaOrchestrationSessionRecord.version_id == version_id)
        stmt = stmt.order_by(QaOrchestrationSessionRecord.updated_at.desc()).limit(max(1, min(limit, 200)))
        rows = list(db.execute(stmt).scalars().all())
        items: list[dict[str, Any]] = []
        for r in rows:
            js = r.session_json if isinstance(r.session_json, dict) else {}
            report = js["report"] if isinstance(js.get("report"), dict) else {}
            summary = report["summary"] if isinstance(report.get("summary"), dict) else {}
            items.append(
                {
                    "run_id": r.session_id,
                    "title": str(js.get("instruction") or r.session_id)[:120],
                    "pack_slug": r.pack_slug,
                    "version_id": r.version_id,
                    "environment": r.environment,
                    "mode": r.mode,
                    "status": str(js.get("runtime_status") or r.state),
                    "release_verdict": str(report.get("release_verdict") or ""),
                    "step_count": int(summary.get("total_sub_goals") or len(js.get("sub_goals") or [])),
                    "passed_count": int(summary.get("passed") or 0),
                    "failed_count": int(summary.get("failed") or 0),
                    "blocked_count": int(summary.get("blocked") or 0),
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                    "updated_at": r.updated_at.isoformat() if r.updated_at else None,
                }
            )
        return {"total": len(items), "items": items}

    def get_run_snapshot(self, db: Session, *, project_id: int, run_id: str) -> dict[str, Any]:
        row = self._load_session_row(db, project_id, run_id)
        js = row.session_json if isinstance(row.session_json, dict) else {}
        traces = governance_store.list_run_traces(db, project_id=project_id, session_id=run_id)
        events = self._broker.list_events(run_id) or list(js.get("events") or ())
        status = str(js.get("runtime_status") or row.state)
        can_crystallize = False
        if status == "COMPLETED" and (js.get("report") or {}).get("release_verdict") == "GO":
            try:
                pack = self._resolve_pack(db, project_id, row.pack_slug)
                self._compile_regression(row, pack, js, "run-preview", "Preview", "")
                can_crystallize = True
            except APIException:
                can_crystallize = False
        return _public_evidence({
            "run_id": run_id,
            "pack_slug": row.pack_slug,
            "environment": row.environment,
            "version_id": row.version_id,
            "status": status,
            "session": js,
            "steps": traces.get("steps") or [],
            "events": events,
            "artifacts": list(js.get("artifacts") or ()),
            "can_crystallize": can_crystallize,
            "report": js.get("report"),
            "stream_url": f"/api/v1/qa-agent/v2/runs/{run_id}/events",
        })

    def get_run_artifact_file(self, db: Session, *, project_id: int, run_id: str, artifact_id: str) -> tuple[Path, str]:
        row = self._load_session_row(db, project_id, run_id)
        js = row.session_json if isinstance(row.session_json, dict) else {}
        artifacts = list(js.get("artifacts") or ())
        matches = [a for a in artifacts if str(a.get("id")) == artifact_id]
        if len(matches) > 1:
            raise APIException(code=409, msg="ARTIFACT_AMBIGUOUS: 历史证据编号重复，需重新采集", http_status=409)
        target_art = matches[0] if matches else None
        if target_art is None and row.state not in _TERMINAL_STATUSES:
            # The project-scoped DB lookup above must succeed before consulting the live index.
            with self._lock:
                ctrl = self._controls.get(run_id)
            if ctrl is not None:
                with ctrl.lock:
                    target_art = ctrl.live_artifacts.get(artifact_id)
        if target_art is None:
            raise APIException(code=404, msg=f"ARTIFACT_NOT_FOUND: 未找到证据 {artifact_id}", http_status=404)
        raw_path = str(target_art.get("path") or "")
        if not raw_path:
            raise APIException(code=404, msg="ARTIFACT_PATH_EMPTY", http_status=404)
        base_root = default_artifacts_root().resolve()
        candidate = Path(raw_path).resolve()
        try:
            candidate.relative_to(base_root)
        except ValueError as exc:
            raise APIException(code=403, msg="ARTIFACT_PATH_FORBIDDEN", http_status=403) from exc
        if not candidate.is_file():
            raise APIException(code=404, msg="ARTIFACT_FILE_MISSING", http_status=404)
        if target_art.get("sha256"):
            with candidate.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != target_art["sha256"]:
                    raise APIException(code=409, msg="ARTIFACT_INTEGRITY: 证据摘要不一致", http_status=409)
        mime = str(target_art.get("mime_type") or mimetypes.guess_type(candidate.name)[0] or "application/octet-stream")
        return candidate, mime

    @staticmethod
    def _compile_regression(row: Any, pack: Any, js: dict[str, Any], clean_sid: str,
                            eff_name: str, eff_desc: str) -> tuple[SuiteSpec, str]:
        report = js["report"] if isinstance(js.get("report"), dict) else {}
        rel_verdict = str(report.get("release_verdict") or "")
        sub_results = list(report.get("sub_goal_results") or ())
        passing_results = [sr for sr in sub_results if isinstance(sr, dict) and sr.get("outcome") == "PASS"]
        if (row.state != "COMPLETED" or rel_verdict != "GO" or not passing_results
                or len(passing_results) != len(sub_results)
                or any(not sr.get("teardown_verified") for sr in passing_results)):
            raise APIException(
                code=422,
                msg="CRYSTALLIZE_NOT_PASSED: 当前任务存在失败步骤或无任何真实通过步骤，拒绝固化为回归套件",
                http_status=422,
            )
        if any(goal.get("business_plan") for goal in (js.get("sub_goals") or [])):
            from sqlalchemy.orm import object_session
            from app.qa_agent.business.regression import compile_suite, validate_suite
            from app.qa_agent.pack_loader import dump_suite_yaml

            business_suite = compile_suite(js, clean_sid, eff_name, eff_desc)
            validate_suite(object_session(row), row.project_id, pack, business_suite, row.environment)
            return business_suite, dump_suite_yaml(business_suite)

        react_trace: list[dict[str, Any]] = []
        for sr in passing_results:
            ev = sr["evidence"] if isinstance(sr.get("evidence"), dict) else {}
            react_trace.extend(list(ev.get("react_trace") or ()))

        yaml_text = ""
        spec: SuiteSpec | None = None
        if react_trace:
            try:
                from app.qa_agent.react_agent import crystallize_react_trace_to_yaml

                spec, yaml_text = crystallize_react_trace_to_yaml(
                    pack,
                    react_trace=react_trace,
                    suite_id=clean_sid,
                    name=eff_name,
                    description=eff_desc,
                    environment=row.environment or "test",
                )
            except (ValueError, PermissionError):
                spec = None

        if spec is None or not spec.steps or any(not step.assertions for step in spec.steps):
            raise APIException(
                code=422, msg="CRYSTALLIZE_NO_CONCRETE_TRACE: 缺少可验证的接口或浏览器轨迹，无法固化",
                http_status=422,
            )

        return spec, yaml_text

    def crystallize_run(
        self,
        db: Session,
        *,
        project_id: int,
        user_id: int = 0,
        run_id: str,
        suite_id: str = "",
        name: str = "",
        description: str = "",
        promote_to_pack: bool = False,
    ) -> dict[str, Any]:
        row = self._load_session_row(db, project_id, run_id)
        js = row.session_json if isinstance(row.session_json, dict) else {}
        pack = self._resolve_pack(db, project_id, row.pack_slug)
        clean_sid = re.sub(r"[^a-z0-9-]+", "-", (suite_id or f"run-{run_id[-8:]}").lower()).strip("-")[:48] or "gen-suite"
        eff_name = (name or f"结晶回归：{str(js.get('instruction') or run_id)[:40]}").strip()[:120]
        eff_desc = (description or str(js.get("instruction") or "由统一 Agent 运行链路结晶沉淀")).strip()[:500]

        spec, yaml_text = self._compile_regression(row, pack, js, clean_sid, eff_name, eff_desc)

        gen_row = QaAgentGeneratedCase(
            project_id=int(project_id),
            pack_slug=pack.slug,
            source_type="unified_run",
            source_ref=f"run:{run_id}",
            goal=eff_desc[:240],
            yaml_spec=yaml_text,
            parsed_spec_json=spec.model_dump(mode="json"),
            model_meta_json={"source": "unified_runtime_crystallize", "run_id": run_id, "steps": len(spec.steps)},
            status="PROMOTED" if promote_to_pack else "DRAFT",
            created_by=user_id,
        )
        promoted = False
        if promote_to_pack:
            from app.qa_agent import service as qa_service

            saved = qa_service.save_suite_to_pack(db, project_id, user_id, pack.slug, yaml_text)
            gen_row.promoted_suite_id = saved["suite_id"]
            promoted = True
        db.add(gen_row)
        db.commit()
        return {
            "compiled_case_id": gen_row.id,
            "suite_id": spec.suite_id,
            "name": spec.name,
            "step_count": len(spec.steps),
            "yaml_spec": yaml_text,
            "promoted": promoted,
        }

    def submit_run_feedback(
        self,
        db: Session,
        *,
        project_id: int,
        run_id: str,
        applied_by: str,
        items: Sequence[dict[str, Any]] | None = None,
        version_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist verified run findings/rules into the knowledge flywheel for future LLM planning."""
        from app.qa_agent.engine.flywheel import record_run_flywheel_feedback

        row = self._load_session_row(db, project_id, run_id)
        js = row.session_json if isinstance(row.session_json, dict) else {}
        return record_run_flywheel_feedback(
            db,
            project_id=project_id,
            run_id=run_id,
            pack_slug=row.pack_slug,
            applied_by=applied_by,
            items=items,
            version_id=version_id or row.version_id,
            session_json=js,
        )

    def get_health_summary(
        self,
        db: Session,
        *,
        project_id: int,
        pack_slug: str = "",
        environment: str = "test",
        probe_env: bool = True,
    ) -> dict[str, Any]:
        env_status = "unknown"
        env_latency_ms = 0
        target_url = ""
        if pack_slug:
            try:
                pack = self._resolve_pack(db, project_id, pack_slug)
                prof = pack.environments.get(environment)
                if prof is not None:
                    target_url = (prof.web_url or prof.api_url or prof.admin_url or "").strip()
            except Exception:
                target_url = ""

        if target_url and probe_env:
            t0 = time.perf_counter()
            try:
                with httpx.Client(timeout=2.5, trust_env=False, verify=True) as client:
                    resp = client.get(target_url, follow_redirects=True)
                env_latency_ms = int((time.perf_counter() - t0) * 1000)
                env_status = "healthy" if 200 <= resp.status_code < 400 else "degraded"
            except Exception:
                env_latency_ms = int((time.perf_counter() - t0) * 1000)
                env_status = "unreachable"
        elif target_url:
            env_status = "configured"

        online_devices = 0
        try:
            from app.qa_agent import mobile_devices

            devices = mobile_devices.discover_local_devices()
            online_devices = sum(1 for d in devices if d.to_public_dict().get("status") == "ready")
        except Exception:
            online_devices = 0

        ai_cfg = None
        try:
            ai_cfg = ai_client.resolve_config(db, project_id)
        except Exception:
            ai_cfg = None
        model_name = str(getattr(ai_cfg, "model", "") or "") if ai_cfg is not None else ""
        llm_ready = ai_cfg is not None
        vlm_ready = bool(
            llm_ready
            and any(k in model_name.lower() for k in ("gemini", "gpt-4o", "gpt-4.1", "claude", "vision", "vl"))
        )
        from app.services.ai_errors import ai_health_registry

        ai_health = ai_health_registry.get(project_id).to_dict()
        llm_verified = bool(llm_ready and ai_health.get("status") == "ok" and ai_health.get("provider_id") == getattr(ai_cfg, "provider_id", None))

        return {
            "environment": environment,
            "target_url": target_url,
            "env_status": env_status,
            "env_latency_ms": env_latency_ms,
            "online_devices": online_devices,
            "llm_ready": llm_ready,
            "llm_verified": llm_verified,
            "ai_health": ai_health,
            "vlm_ready": vlm_ready,
            "model_name": model_name,
        }

    def get_pack_extensions(self, db: Session, *, project_id: int, pack_slug: str) -> dict[str, Any]:
        """Expose private pack multi-system URLs, AST-audited custom probes & cross-check templates."""
        pack = self._resolve_pack(db, project_id, pack_slug)
        extra_systems = {
            env_key: dict(env_cfg.extra_urls or {})
            for env_key, env_cfg in pack.environments.items()
            if env_cfg.extra_urls
        }
        return {
            "pack_slug": pack.slug,
            "extra_systems": extra_systems,
            "custom_probes": [
                {
                    "probe_id": p.probe_id,
                    "title": p.title or p.probe_id,
                    "description": p.description,
                    "risk_level": p.risk_level,
                    "timeout_seconds": p.timeout_seconds,
                    "tags": list(p.tags),
                }
                for p in pack.custom_probes.values()
            ],
            "cross_checks": [
                {
                    "check_id": c.check_id,
                    "title": c.title,
                    "description": c.description,
                    "environment": c.environment,
                    "compare_mode": c.compare_mode,
                    "source_count": len(c.sources),
                    "systems": [s.label or s.system_key for s in c.sources],
                }
                for c in pack.cross_checks.values()
            ],
        }

    def run_pack_probe(
        self,
        db: Session,
        *,
        project_id: int,
        user_id: int = 0,
        pack_slug: str,
        probe_id: str,
        environment: str = "test",
        version_id: str | None = None,
        sync_mode: bool = False,
    ) -> dict[str, Any]:
        """Execute a registered AST-audited custom probe through unified AgentRuntime."""
        pack = self._resolve_pack(db, project_id, pack_slug)
        probe = pack.custom_probes.get(probe_id)
        if probe is None:
            raise APIException(code=404, msg=f"PROBE_NOT_FOUND: 未找到探针 {probe_id}", http_status=404)
        run_id = f"run-{uuid.uuid4().hex[:12]}"
        ctrl = self._get_or_create_control(run_id)
        goal = SubGoalSpec(
            sub_goal_id="SG-01",
            title=f"[探针] {probe.title or probe.probe_id}"[:160],
            mode="code_act_sandbox",
            target_ref=f"probe:{probe.probe_id}",
            risk_level=probe.risk_level,
            client_targets=["desktop_chromium"],
            instruction_excerpt=f"```python\n{probe.code}\n```",
        )
        session = OrchestrationSession(
            session_id=run_id,
            pack_slug=pack.slug,
            instruction=f"运行自定义探针：{probe.title or probe.probe_id}",
            environment=environment,
            state="PLAN_FROZEN",
            risk_level=probe.risk_level,
            client_targets=["desktop_chromium"],
            sub_goals=[goal],
            plan_digest=stable_digest([run_id, pack.slug, probe.probe_id]),
        )
        self._emit_and_buffer(run_id, "run_started", {"run_id": run_id, "pack_slug": pack.slug, "probe_id": probe.probe_id})
        if sync_mode:
            return self._run_sub_goals_and_finalize(
                db, project_id=project_id, user_id=user_id, pack=pack, session=session, ctrl=ctrl, version_id=version_id
            )
        ctrl.status = "QUEUED"
        self._persist_session(db, project_id=project_id, session=session, status="QUEUED", version_id=version_id)
        db.commit()
        self._submit_background_execution(
            project_id=project_id, user_id=user_id, pack=pack, session=session, ctrl=ctrl, version_id=version_id
        )
        return self._build_run_response(session, "QUEUED", [], [], [])

    def run_cross_system_check(
        self,
        db: Session,
        *,
        project_id: int,
        user_id: int = 0,
        pack_slug: str,
        check_id: str = "",
        inline_spec: dict[str, Any] | None = None,
        environment: str = "test",
        version_id: str | None = None,
        http_client_factory: Callable[[int], httpx.Client] | None = None,
    ) -> dict[str, Any]:
        """Run a multi-role cross-system reconciliation inside a tracked unified run."""
        from app.qa_agent.engine.cross_system import run_cross_system_reconciliation
        from app.qa_agent.schema import CrossSystemCheckSpec

        pack = self._resolve_pack(db, project_id, pack_slug)
        if check_id:
            spec = pack.cross_checks.get(check_id)
            if spec is None:
                raise APIException(code=404, msg=f"CROSS_CHECK_NOT_FOUND: 未找到对账模板 {check_id}", http_status=404)
        elif inline_spec:
            spec = CrossSystemCheckSpec.model_validate(inline_spec)
        else:
            raise APIException(code=400, msg="CROSS_CHECK_REQUIRED: 请提供 check_id 或 inline_spec", http_status=400)

        run_id = f"run-{uuid.uuid4().hex[:12]}"
        ctrl = self._get_or_create_control(run_id)
        goal = SubGoalSpec(
            sub_goal_id="SG-01",
            title=f"[对账] {spec.title}"[:160],
            mode="pack_v2_scenario",
            target_ref=f"cross_check:{spec.check_id}",
            risk_level="L0",
            client_targets=["api"],
        )
        session = OrchestrationSession(
            session_id=run_id,
            pack_slug=pack.slug,
            instruction=f"跨系统对账：{spec.title}",
            environment=environment,
            state="EXECUTE",
            risk_level="L0",
            client_targets=["api"],
            sub_goals=[goal],
            plan_digest=stable_digest([run_id, pack.slug, spec.check_id]),
        )
        self._emit_and_buffer(run_id, "run_started", {"run_id": run_id, "pack_slug": pack.slug, "check_id": spec.check_id})
        def relay(et: str, ep: dict[str, Any]) -> None:
            self._emit_and_buffer(run_id, et, ep, step_index=0)

        res = run_cross_system_reconciliation(
            db,
            project_id,
            pack,
            run_id=run_id,
            environment=environment,
            spec=spec,
            http_client_factory=http_client_factory,
            on_event=relay,
        )
        outcome = str(res["outcome"])
        findings: list[dict[str, Any]] = []
        if outcome == "FAIL":
            fp = compute_defect_fingerprint(
                pack_slug=pack.slug, target_ref=f"cross_check:{spec.check_id}", sub_goal_id="SG-01", outcome="FAIL", reason=res["reason"]
            )
            governance_store.upsert_defect_ledger_entry(
                db,
                project_id=project_id,
                pack_slug=pack.slug,
                fingerprint=fp,
                title=f"[跨系统对账] {spec.title}"[:260],
                severity="P0",
                version_id=version_id,
                root_cause=res["reason"],
                fix_suggestion="检查冲突系统的缓存失效策略、配置同步 TTL 与角色权限边界",
                repro_pack={"run_id": run_id, "check_id": spec.check_id, "conflicts": res["conflicts"]},
                status="OPEN",
            )
            finding = {"fingerprint": fp, "title": spec.title, "severity": "P0", "reason": res["reason"], "conflicts": res["conflicts"]}
            findings.append(finding)
            self._emit_and_buffer(run_id, "defect_created", finding, step_index=0)

        trace = RunTraceStep(
            step_index=0,
            step_id="SG-01",
            status=outcome,  # type: ignore[arg-type]
            thought=f"跨系统对账：{spec.title}",
            action={"kind": "cross_system_check", "check_id": spec.check_id, "sources": len(spec.sources)},
            observation={"outcome": outcome, "reason": res["reason"], "conflicts": len(res["conflicts"])},
            duration_ms=int(res["duration_ms"]),
        )
        governance_store.append_run_traces(db, project_id=project_id, session_id=run_id, steps=[trace])
        self._emit_and_buffer(
            run_id,
            "step_finished",
            {"sub_goal_id": "SG-01", "title": spec.title, "outcome": outcome, "reason": res["reason"], "duration_ms": res["duration_ms"]},
            step_index=0,
        )
        verdict = "NO_GO" if outcome == "FAIL" else ("NEEDS_INFO" if outcome == "BLOCKED" else "GO")
        report: dict[str, Any] = {
            "session_id": run_id,
            "run_id": run_id,
            "pack_slug": pack.slug,
            "environment": environment,
            "release_verdict": verdict,
            "summary": {"total_sub_goals": 1, "passed": 1 if outcome == "PASS" else 0, "failed": 1 if outcome == "FAIL" else 0, "blocked": 1 if outcome == "BLOCKED" else 0},
            "findings": findings,
            "sub_goal_results": [{"sub_goal_id": "SG-01", "title": spec.title, "mode": "cross_system_check", "outcome": outcome, "reason": res["reason"], "evidence": res}],
        }
        report["report_proof"] = stable_digest(report)
        session.report = report
        session.state = "REPORT"
        self._commit_terminal(
            db, project_id, version_id, session, ctrl, "COMPLETED",
            {"status": "COMPLETED", "release_verdict": verdict, "summary": report["summary"]},
        )
        return self._build_run_response(session, "COMPLETED", [], report["sub_goal_results"], findings)

    def search_knowledge(
        self,
        db: Session,
        *,
        project_id: int,
        pack_slug: str,
        query: str,
        top_k: int = 8,
        version_id: str | None = None,
        environment: str = "test",
    ) -> dict[str, Any]:
        from app.qa_agent.engine.knowledge_hub import retrieve_test_knowledge

        pack = self._resolve_pack(db, project_id, pack_slug) if pack_slug else None
        return retrieve_test_knowledge(db, project_id=project_id, pack=pack, query=query, top_k=top_k,
                                       version_id=version_id, environment=environment)

    def create_knowledge_rule(
        self,
        db: Session,
        *,
        project_id: int,
        pack_slug: str,
        title: str,
        detail: str = "",
        redline: bool = False,
        version_id: str | None = None,
        environment: str = "test",
        applied_by: str = "qa-engineer",
    ) -> dict[str, Any]:
        from app.qa_agent.engine.knowledge_hub import create_custom_knowledge_rule

        return create_custom_knowledge_rule(
            db,
            project_id=project_id,
            pack_slug=pack_slug,
            title=title,
            detail=detail,
            redline=redline,
            version_id=version_id,
            environment=environment,
            applied_by=applied_by,
        )

    def delete_knowledge_rule(self, db: Session, *, project_id: int, rule_id: str) -> dict[str, Any]:
        from app.qa_agent.engine.knowledge_hub import delete_custom_knowledge_rule

        return delete_custom_knowledge_rule(db, project_id=project_id, rule_id=rule_id)

    def preview_pack_doc(self, db: Session, *, project_id: int, pack_slug: str, doc_path: str) -> dict[str, Any]:
        from app.qa_agent.engine.knowledge_hub import preview_pack_doc

        pack = self._resolve_pack(db, project_id, pack_slug)
        return preview_pack_doc(pack, doc_path=doc_path)

    def update_defect_status(
        self,
        db: Session,
        *,
        project_id: int,
        fingerprint: str,
        status: str,
        pack_slug: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        from app.qa_agent.engine.knowledge_hub import update_defect_ledger_status

        return update_defect_ledger_status(
            db,
            project_id=project_id,
            fingerprint=fingerprint,
            pack_slug=pack_slug,
            status=status,
            note=note,
        )

    def inherit_default_ai_provider(self, db: Session, *, project_id: int) -> dict[str, Any]:
        from app.qa_agent.engine.knowledge_hub import inherit_default_ai_provider

        return inherit_default_ai_provider(db, project_id=project_id)

    def evaluate_ci_quality_gate(
        self,
        db: Session,
        *,
        project_id: int,
        pack_slug: str,
        version_id: str | None = None,
        version_code: str | None = None,
    ) -> dict[str, Any]:
        """Machine-readable CI/CD release gate verdict for automated push/deploy pipelines."""
        from app.models.qa_governance import QaReleaseVersion
        from app.qa_agent import acceptance_engine

        ver_row = None
        if version_id:
            ver_row = db.execute(
                select(QaReleaseVersion).where(
                    QaReleaseVersion.id == version_id,
                    QaReleaseVersion.project_id == int(project_id),
                )
            ).scalar_one_or_none()
        elif version_code:
            ver_row = db.execute(
                select(QaReleaseVersion)
                .where(
                    QaReleaseVersion.project_id == int(project_id),
                    QaReleaseVersion.pack_slug == pack_slug,
                    QaReleaseVersion.version_code == version_code,
                )
                .order_by(QaReleaseVersion.created_at.desc())
                .limit(1)
            ).scalar_one_or_none()
        else:
            ver_row = db.execute(
                select(QaReleaseVersion)
                .where(
                    QaReleaseVersion.project_id == int(project_id),
                    QaReleaseVersion.pack_slug == pack_slug,
                )
                .order_by(QaReleaseVersion.created_at.desc())
                .limit(1)
            ).scalar_one_or_none()

        if ver_row is None or ver_row.pack_slug != pack_slug:
            return {
                "pack_slug": pack_slug,
                "version_id": "",
                "version_code": version_code or "",
                "verdict": "NO_GO",
                "pass_gate": False,
                "exit_code": 1,
                "blocking_gates": [{"code": "NO_RELEASE_VERSION", "severity": "BLOCKER", "message": "未找到关联的发布版本记录"}],
            }

        readiness = acceptance_engine.compute_version_readiness(db, project_id=project_id, version_id=ver_row.id)
        verdict = str(ver_row.status if ver_row.status in ("GO", "CONDITIONAL_GO", "NO_GO") else readiness["recommended_verdict"])
        pass_gate = bool(
            (ver_row.status == "GO" and readiness["can_go"])
            or (ver_row.status == "CONDITIONAL_GO" and readiness["can_conditional_go"])
            or (ver_row.status not in ("GO", "CONDITIONAL_GO", "NO_GO") and readiness["can_go"])
        )
        return {
            "pack_slug": pack_slug,
            "version_id": ver_row.id,
            "version_code": ver_row.version_code,
            "version_status": ver_row.status,
            "verdict": verdict if pass_gate else "NO_GO",
            "recommended_verdict": readiness["recommended_verdict"],
            "pass_gate": pass_gate,
            "exit_code": 0 if pass_gate else 1,
            "can_go": readiness["can_go"],
            "can_conditional_go": readiness["can_conditional_go"],
            "blocking_gates": readiness["blocking_gates"],
            "execution": readiness["execution"],
            "defects": readiness["defects"],
        }


agent_runtime = AgentRuntime()
