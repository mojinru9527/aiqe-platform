"""M2 / TA-010：DAG 调度器（13 号 §6.3）。

职责：把 Workflow graph 实例化为 NodeRun，按 depends_on 推进 READY，
限制并行度，失败阻断（fail_fast / 依赖传播），终态收口 Run，并支持 Worker 重启恢复。

不负责真正执行节点：dispatch 回调由调用方接到 execution_jobs / worker。
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.aiqe.redaction import redact_mapping
from app.aiqe.models.run import NodeRun, RunAssertionResult, StepAttempt, TestRun
from app.aiqe.models.workflow import ResourceLock
from app.aiqe.services import resource_lock
from app.aiqe.services.node_category import (
    CATEGORY_BUSINESS,
    ORACLE_LAYERS,
    graph_node_by_key,
    node_category,
)
from app.aiqe.services.run_state import apply_transition

NODE_TERMINAL = frozenset({"PASSED", "FAILED", "BLOCKED", "SKIPPED", "CANCELED", "ERROR"})
NODE_TERMINAL_EVENTS: dict[str, str] = {
    "PASSED": "node.completed",
    "FAILED": "node.failed",
    "BLOCKED": "node.blocked",
    "SKIPPED": "node.skipped",
    "CANCELED": "node.canceled",
    "ERROR": "node.failed",
}
NODE_FAILED = frozenset({"FAILED", "ERROR", "TIMED_OUT"})
ACTIVE_NODE = frozenset({"READY", "RUNNING"})

Dispatch = Callable[[NodeRun], None]
Prepare = Callable[[NodeRun], str | None]


def _node_defs(graph: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {node["key"]: node for node in graph.get("nodes", [])}


def _deps(graph: dict[str, Any]) -> dict[str, list[str]]:
    return {
        node["key"]: [str(dep) for dep in (node.get("depends_on") or [])]
        for node in graph.get("nodes", [])
    }


def _edge_conditions(graph: dict[str, Any]) -> dict[tuple[str, str], str]:
    conditions: dict[tuple[str, str], str] = {}
    for edge in graph.get("edges") or []:
        source = str(edge.get("from") or "")
        target = str(edge.get("to") or "")
        if source and target:
            conditions[(source, target)] = str(edge.get("condition") or "success").lower()
    return conditions


def _policy(graph: dict[str, Any]) -> tuple[int, bool, str | None]:
    policy = graph.get("run_policy") or {}
    try:
        parallel = max(1, int(policy.get("max_parallel_nodes", 3)))
    except (TypeError, ValueError):
        parallel = 3
    cleanup = policy.get("cleanup_node")
    return parallel, bool(policy.get("fail_fast", False)), cleanup


def _retry_limit(graph: dict[str, Any]) -> int:
    """节点最大尝试次数（batch-340）：`retry.max_attempts`，默认 1（不重试）。"""
    retry = graph.get("retry") or {}
    try:
        value = int(retry.get("max_attempts", 1))
    except (TypeError, ValueError):
        value = 1
    return max(1, min(value, 5))


def _finalize_attempt(
    db: Session,
    node_row: NodeRun,
    status: str,
    error_class: str | None = None,
    outputs: Mapping[str, Any] | None = None,
) -> StepAttempt:
    """把当前 StepAttempt 收口（batch-340）：失败也保留，供 attempt 时间线查询。"""
    attempt = db.scalar(
        select(StepAttempt)
        .where(StepAttempt.node_run_id == node_row.id)
        .order_by(StepAttempt.attempt_no.desc())
    )
    now = datetime.now(UTC)
    if attempt is None:
        attempt = StepAttempt(
            node_run_id=node_row.id,
            step_key=node_row.node_key,
            attempt_no=max(1, int(node_row.attempt_count or 1)),
            started_at=node_row.started_at or now,
        )
        db.add(attempt)
    attempt.status = status
    attempt.finished_at = now
    if error_class:
        attempt.error_json = {"class": error_class}
    if outputs:
        attempt.output_summary_json = dict(outputs)
    db.flush()
    return attempt


def create_node_runs(db: Session, run_id: str, graph: dict[str, Any]) -> list[NodeRun]:
    rows = list(db.scalars(select(NodeRun).where(NodeRun.run_id == run_id)))
    existing = {row.node_key: row for row in rows}
    for node in graph.get("nodes", []):
        key = node["key"]
        if key in existing:
            continue
        row = NodeRun(
            run_id=run_id,
            node_key=key,
            driver_key=str(node.get("driver") or ""),
            status="PENDING",
            input_ref=node.get("input") or {},
            assertions_json=list(node.get("assertions") or []),
            outputs_spec_json=dict(node.get("outputs") or {}),
            output_schema_json=node.get("output_schema"),
            capability=str(node.get("capability") or ""),
            resource_keys_json=node.get("resource_keys") or [],
        )
        db.add(row)
        existing[key] = row
    db.flush()
    return list(existing.values())


def _condition_satisfied(condition: str, status: str) -> bool:
    if condition == "success":
        return status == "PASSED"
    if condition == "failure":
        return status in NODE_FAILED
    if condition == "always":
        return status in NODE_TERMINAL
    return False


def _satisfied(
    key: str,
    defs: dict[str, dict[str, Any]],
    deps: dict[str, list[str]],
    statuses: dict[str, str],
    cleanup: str | None,
    conditions: dict[tuple[str, str], str] | None = None,
) -> bool:
    node = defs[key]
    if node.get("type") == "cleanup" or node.get("depends_on_terminal") or key == cleanup:
        return all(
            statuses.get(other, "PENDING") in NODE_TERMINAL
            for other in defs
            if other != key
        )
    edge_conditions = conditions or {}
    for dep in deps.get(key, []):
        condition = edge_conditions.get((dep, key), "success")
        if not _condition_satisfied(condition, statuses.get(dep, "PENDING")):
            return False
    return True


def _block_downstream(
    key: str,
    deps: dict[str, list[str]],
    rows: dict[str, NodeRun],
    skip: set[str],
    defs: dict[str, dict[str, Any]] | None = None,
    cleanup: str | None = None,
) -> None:
    for other, other_deps in deps.items():
        if key in other_deps and other not in skip:
            if cleanup and (
                other == cleanup or (defs or {}).get(other, {}).get("type") == "cleanup"
            ):
                # cleanup 节点必须在其它节点终态后仍可执行，不被失败传播吞掉。
                continue
            row = rows.get(other)
            if row is not None and row.status not in NODE_TERMINAL:
                row.status = "BLOCKED"
                skip.add(other)
                _block_downstream(other, deps, rows, skip, defs, cleanup)


def _finalize_graph_default() -> dict[str, Any]:
    return {"nodes": [], "edges": []}


def _finalize(db: Session, run: TestRun, rows: list[NodeRun], graph: dict[str, Any]) -> None:
    if run.status in {"COMPLETED", "BLOCKED", "CANCELED", "ERROR"}:
        return
    if any(row.status not in NODE_TERMINAL for row in rows):
        return
    if run.status != "RUNNING":
        return
    statuses = {row.node_key: row.status for row in rows}
    business_rows = [
        row
        for row in rows
        if node_category(graph_node_by_key(graph, row.node_key), driver=row.driver_key)
        == CATEGORY_BUSINESS
    ]
    inferred = "FAIL" if any(status in NODE_FAILED for status in statuses.values()) else (
        "INCOMPLETE" if any(status == "BLOCKED" for status in statuses.values()) else "PASS"
    )
    evidence_gaps: list[str] = []
    business_gate: str = ""
    if inferred == "PASS":
        # V16-009：Run PASS 必须有业务 Oracle 且业务节点全部 PASSED。
        if not business_rows:
            inferred = "INCOMPLETE"
            business_gate = "NO_BUSINESS_ORACLE"
        elif any(row.status != "PASSED" for row in business_rows):
            inferred = "INCOMPLETE"
            business_gate = "BUSINESS_NODE_NOT_PASSED"
        else:
            passed_assertions = db.scalar(
                select(func.count())
                .select_from(RunAssertionResult)
                .join(StepAttempt, StepAttempt.id == RunAssertionResult.step_attempt_id)
                .join(NodeRun, NodeRun.id == StepAttempt.node_run_id)
                .where(
                    NodeRun.run_id == run.id,
                    RunAssertionResult.status == "PASS",
                    RunAssertionResult.oracle_layer.in_(tuple(ORACLE_LAYERS)),
                    RunAssertionResult.severity.in_(("P0", "P1")),
                )
            )
            if not int(passed_assertions or 0):
                inferred = "INCOMPLETE"
                business_gate = "NO_REQUIRED_ASSERTION_PASS"
    # V16-008：Regression Scope 的 mandatory 节点必须全部执行且 PASSED；
    # 缺失（被排除/未创建）或未通过一律不得把 Run 汇总为 PASS。
    scope_snapshot = (run.environment_snapshot_json or {}).get("scope_snapshot") or {}
    mandatory_keys = [str(key) for key in (scope_snapshot.get("mandatory_node_keys") or [])]
    if mandatory_keys:
        absent = [key for key in mandatory_keys if key not in statuses]
        if absent:
            if inferred == "PASS":
                inferred = "INCOMPLETE"
            business_gate = business_gate or "MANDATORY_NODE_MISSING"
        elif inferred == "PASS" and any(statuses[key] != "PASSED" for key in mandatory_keys):
            inferred = "INCOMPLETE"
            business_gate = business_gate or "MANDATORY_NOT_PASSED"
    if inferred == "PASS":
        # AUD-008：证据未完成（PENDING_UPLOAD/CORRUPTED）时不能汇总为可发布 PASS。
        from app.aiqe.services.artifact_service import incompleteness_reasons

        evidence_gaps = incompleteness_reasons(db, run.id)
        if evidence_gaps:
            inferred = "INCOMPLETE"
    apply_transition(run, "COMPLETED", outcome=inferred)
    run.finished_at = datetime.now(UTC)
    emit_event(
        db,
        run_id=run.id,
        event_type="run.completed",
        payload={
            "status": run.status,
            "outcome": run.outcome,
            "node_count": len(rows),
            "business_nodes": len(business_rows),
            "business_gate": business_gate,
            "evidence_gaps": evidence_gaps,
        },
        producer_event_id=f"run-completed:{run.id}",
    )


def finalize_run(
    db: Session, run_id: str, graph: dict[str, Any] | None = None
) -> TestRun:
    """Public 收口入口（Reconciler / Dogfood 使用）：节点都已终态时收敛 Run。"""
    run = db.scalar(select(TestRun).where(TestRun.id == run_id).with_for_update())
    if run is None:
        raise LookupError(run_id)
    rows = list(db.scalars(select(NodeRun).where(NodeRun.run_id == run_id)))
    _finalize(db, run, rows, graph or _finalize_graph_default())
    db.flush()
    return run


def schedule(
    db: Session,
    run_id: str,
    graph: dict[str, Any],
    *,
    dispatch: Dispatch | None = None,
    prepare: Prepare | None = None,
    preflight: Callable[[NodeRun], bool] | None = None,
    blocked_detail: Callable[[NodeRun, dict[str, Any]], None] | None = None,
    ttl_seconds: int = 60,
) -> list[NodeRun]:
    run = db.scalar(select(TestRun).where(TestRun.id == run_id).with_for_update())
    if run is None:
        raise LookupError(run_id)
    if run.status == "QUEUED":
        apply_transition(run, "RUNNING")
        run.started_at = run.started_at or datetime.now(UTC)
    elif run.status != "RUNNING":
        return list(db.scalars(select(NodeRun).where(NodeRun.run_id == run_id)))

    rows = create_node_runs(db, run_id, graph)
    by_key = {row.node_key: row for row in rows}
    defs = _node_defs(graph)
    deps = _deps(graph)
    parallel, _fail_fast, cleanup = _policy(graph)
    conditions = _edge_conditions(graph)

    progressed = True
    while progressed:
        progressed = False
        statuses = {row.node_key: row.status for row in rows}
        active = sum(1 for row in rows if row.status in ACTIVE_NODE)
        for key, row in by_key.items():
            if active >= parallel:
                break
            if row.status != "PENDING":
                continue
            if not _satisfied(key, defs, deps, statuses, cleanup, conditions):
                continue
            if preflight is not None and not preflight(row):
                # AUD-005：能力/Runner 不满足时，Launch 前直接 BLOCKED，不创建空跑 Job。
                row.status = "BLOCKED"
                row.error_class = "PREFLIGHT_BLOCKED"
                row.finished_at = datetime.now(UTC)
                if blocked_detail is not None:
                    blocked_detail(row, {"code": "PREFLIGHT_BLOCKED", "node_key": key})
                else:
                    row.output_ref = {
                        **(row.output_ref or {}),
                        "preflight": {"code": "PREFLIGHT_BLOCKED"},
                    }
                statuses[key] = "BLOCKED"
                continue
            if prepare is not None:
                error_code = prepare(row)
                if error_code:
                    row.status = "BLOCKED"
                    row.error_class = error_code
                    statuses[key] = "BLOCKED"
                    skip = {key}
                    _block_downstream(
                        key, deps, by_key, skip, defs=defs, cleanup=cleanup
                    )
                    progressed = True
                    continue
            acquired: list[tuple[str, int]] = []
            try:
                for resource in row.resource_keys_json or []:
                    acquired.append(
                        (
                            resource,
                            resource_lock.acquire(
                                db,
                                str(resource),
                                f"{run_id}:{key}",
                                ttl_seconds=ttl_seconds,
                            ),
                        )
                    )
            except resource_lock.LockUnavailable:
                for resource, token in acquired:
                    resource_lock.release(db, resource, token)
                continue
            row.status = "READY"
            row.attempt_count = int(row.attempt_count or 0) + 1
            statuses[key] = "READY"
            active += 1
            progressed = True
            emit_event(
                db,
                run_id=run_id,
                event_type="node.ready",
                payload={"node_key": key, "attempt": int(row.attempt_count or 0)},
                producer_event_id=f"{row.id}:{int(row.attempt_count or 0)}:node.ready",
                node_run_id=row.id,
            )
            if dispatch is not None:
                dispatch(row)

    _finalize(db, run, rows, graph)
    db.flush()
    return rows


def mark_running(db: Session, run_id: str, node_key: str) -> NodeRun:
    row = db.scalar(
        select(NodeRun).where(NodeRun.run_id == run_id, NodeRun.node_key == node_key)
    )
    if row is None:
        raise LookupError(node_key)
    if row.status == "READY":
        row.status = "RUNNING"
        row.started_at = row.started_at or datetime.now(UTC)
        # batch-340：每次节点启动落一条 StepAttempt（重试追加 attempt_no）。
        attempt_no = max(1, int(row.attempt_count or 1))
        existing = db.scalar(
            select(StepAttempt).where(
                StepAttempt.node_run_id == row.id,
                StepAttempt.attempt_no == attempt_no,
            )
        )
        if existing is None:
            db.add(
                StepAttempt(
                    node_run_id=row.id,
                    step_key=row.node_key,
                    attempt_no=attempt_no,
                    status="RUNNING",
                    started_at=row.started_at,
                    external_execution_ref=str(row.execution_job_id or ""),
                )
            )
        db.flush()
    return row


def complete_node(
    db: Session,
    run_id: str,
    node_key: str,
    status: str,
    graph: dict[str, Any],
    *,
    error_class: str | None = None,
    outputs: Mapping[str, Any] | None = None,
    fencing_token: int | None = None,
) -> TestRun:
    if status not in NODE_TERMINAL:
        raise ValueError(f"非法节点终态: {status}")
    safe_outputs = redact_mapping(dict(outputs)) if outputs else None
    rows = list(db.scalars(select(NodeRun).where(NodeRun.run_id == run_id)))
    by_key = {row.node_key: row for row in rows}
    row = by_key.get(node_key)
    if row is None:
        raise LookupError(node_key)
    if fencing_token is not None:
        # AUD-006：旧 Worker 的迟到结果必须被拒绝（fencing token 过旧）。
        from app.aiqe.services.lease import assert_writable

        assert_writable(db, node_run_id=row.id, fencing_token=fencing_token)
    row.status = status
    row.finished_at = datetime.now(UTC)
    if error_class:
        row.error_class = error_class
    if safe_outputs:
        row.output_ref = {**(row.output_ref or {}), **safe_outputs}
    # batch-340：attempt 终态先落库（失败 attempt 永久保留，重试追加新 attempt）。
    _finalize_attempt(db, row, status, error_class, safe_outputs)
    node_event = NODE_TERMINAL_EVENTS.get(status)
    if node_event:
        emit_event(
            db,
            run_id=run_id,
            event_type=node_event,
            payload={
                "node_key": node_key,
                "status": status,
                "error_class": error_class or "",
                "attempt": int(row.attempt_count or 0),
            },
            producer_event_id=f"{row.id}:{int(row.attempt_count or 0)}:{node_event}",
            node_run_id=row.id,
        )

    for resource in row.resource_keys_json or []:
        try:
            token = resource_lock.acquire(
                db, str(resource), f"{run_id}:{node_key}", ttl_seconds=1
            )
            resource_lock.release(db, str(resource), token)
        except resource_lock.LockUnavailable:
            # A live holder owns this resource. Only release locks acquired above.
            continue

    run = db.scalar(select(TestRun).where(TestRun.id == run_id).with_for_update())
    if run is None:
        raise LookupError(run_id)

    deps = _deps(graph)
    _parallel, fail_fast, _cleanup = _policy(graph)

    # batch-340：失败但仍有重试额度 → 节点回 PENDING（等下一次 schedule），Run 保持 RUNNING；
    # 失败 attempt 已在 StepAttempt 中保留，不会被重试覆盖。fail_fast 时保持既有阻断语义。
    if (
        status in NODE_FAILED
        and not fail_fast
        and run.status == "RUNNING"
        and int(row.attempt_count or 0) < _retry_limit(graph)
    ):
        row.status = "PENDING"
        row.finished_at = None
        row.error_class = ""
        db.flush()
        return run

    if status in NODE_FAILED and fail_fast:
        for other in rows:
            if other.status not in NODE_TERMINAL:
                other.status = "BLOCKED"
        if run.status == "RUNNING":
            apply_transition(run, "BLOCKED")
        run.finished_at = datetime.now(UTC)
        db.flush()
        return run

    if status in NODE_FAILED or status in {"BLOCKED", "CANCELED"}:
        _block_downstream(node_key, deps, by_key, {node_key})

    _finalize(db, run, rows, graph)
    db.flush()
    return run


def recover(
    db: Session,
    run_id: str,
    graph: dict[str, Any],
    *,
    dispatch: Dispatch | None = None,
) -> list[NodeRun]:
    """Worker 重启恢复：RUNNING 节点若锁已过期/丢失 → 回到 PENDING 重新调度。"""
    rows = list(db.scalars(select(NodeRun).where(NodeRun.run_id == run_id)))
    now = datetime.now(UTC)
    for row in rows:
        if row.status != "RUNNING":
            continue
        owner = f"{run_id}:{row.node_key}"
        live = False
        for resource in row.resource_keys_json or []:
            lock = db.get(ResourceLock, str(resource))
            if lock is None or lock.owner_id != owner:
                continue
            expires = lock.expires_at
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=UTC)
            if expires > now:
                live = True
                break
        if not live:
            row.status = "PENDING"
    db.flush()
    return schedule(db, run_id, graph, dispatch=dispatch)

def emit_event(
    db,
    *,
    run_id: str,
    event_type: str,
    payload: dict,
    node_run_id: str | None = None,
    producer: str = "system",
    producer_event_id: str | None = None,
    step_attempt_id: str | None = None,
    correlation_id: str | None = None,
):
    """AUD-006 兼容事件入口：委托给 event_service.append_event（幂等由调用方负责）。"""
    from app.aiqe.services.event_service import append_event

    body = dict(payload or {})
    body.setdefault("schema_version", "1.0")
    return append_event(
        db,
        run_id=run_id,
        event_type=event_type,
        payload=body,
        producer=producer,
        producer_event_id=producer_event_id,
        node_run_id=node_run_id,
        step_attempt_id=step_attempt_id,
        correlation_id=correlation_id,
    )
