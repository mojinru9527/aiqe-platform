"""AIQE 执行服务（v1.4 FIX-001/002/003/004/006/008 的服务层编排）。

流程（in-process 与外部 Runner 共用同一收口逻辑）：
1. READY 前解析输入（RunContext）→ 失败则 BLOCKED，不派发；
2. 节点执行（NodeExecutor / 外部上报）→ DriverResult；
3. Assertion Runtime 执行机器断言并落 `run_assertion_results`；
4. 按节点声明的 outputs 提取结构化输出（失败 = OUTPUT_SCHEMA_MISMATCH）；
5. 证据脱敏后写 Artifact；大文件只存 URI/sha256；
6. 通过唯一状态机收口 NodeRun/TestRun，并写 RunEvent。

任何一步都不能把 NOT_EVALUATED / BLOCKED 折算成 PASS。
"""
from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.aiqe.models.run import NodeRun, StepAttempt, TestRun
from app.aiqe.redaction import SecretLeakError
from app.aiqe.schemas.contracts import DriverResult, EvidenceFile
from app.aiqe.security import PolicyDecision, TargetPolicy, resolve_execution_policy
from app.aiqe.services import assertion_service, dag_scheduler, evidence_redactor
from app.aiqe.services.artifact_service import put_artifact
from app.aiqe.services.event_service import append_event
from app.aiqe.services.node_category import (
    CATEGORY_BUSINESS,
    graph_node_by_key,
    node_category,
)
from app.aiqe.services.node_executor import NodeExecution, execute_node
from app.aiqe.services.run_context import (
    EnvSecretProvider,
    RunContext,
    VariableResolutionError,
)
from app.aiqe.services.secret_vault import (
    SecretHandleError,
    SecretVault,
    SecretVaultUnavailable,
    get_secret_vault,
    revoke_run_handles,
)
from app.core.config import settings

logger = logging.getLogger(__name__)

TEXT_ARTIFACT_TYPES = frozenset({"request", "response", "log", "dom", "a11y", "report", "db_snapshot"})


def _now() -> datetime:
    return datetime.now(UTC)


def _event(
    db: Session,
    run_id: str,
    event_type: str,
    payload: dict[str, Any],
    *,
    node: NodeRun | None = None,
    attempt: StepAttempt | None = None,
    producer: str = "node",
    producer_event_id: str | None = None,
) -> None:
    safe_payload = {"schema_version": "1.0", **payload}
    append_event(
        db,
        run_id=run_id,
        event_type=event_type,
        payload=safe_payload,
        producer=producer,  # type: ignore[arg-type]
        node_run_id=node.id if node else None,
        step_attempt_id=attempt.id if attempt else None,
        producer_event_id=producer_event_id,
    )


def _latest_attempt(db: Session, node: NodeRun) -> StepAttempt | None:
    return db.scalar(
        select(StepAttempt)
        .where(StepAttempt.node_run_id == node.id)
        .order_by(StepAttempt.attempt_no.desc())
    )


def _graph_node(graph: Mapping[str, Any], node_key: str) -> dict[str, Any]:
    for node in graph.get("nodes") or []:
        if isinstance(node, Mapping) and str(node.get("key")) == node_key:
            return dict(node)
    return {}


def _secret_provider(run: TestRun, explicit: Any = None):
    if explicit is not None:
        return explicit
    snapshot = run.environment_snapshot_json or {}
    secrets = snapshot.get("secrets") if isinstance(snapshot, Mapping) else None
    if isinstance(secrets, Mapping):
        from app.aiqe.services.run_context import MappingSecretProvider

        return MappingSecretProvider(secrets)
    return EnvSecretProvider()


def prepare_node(
    db: Session,
    run: TestRun,
    node: NodeRun,
    graph: Mapping[str, Any],
    *,
    secret_provider: Any = None,
) -> str | None:
    """解析节点输入并持久化脱敏快照；返回错误码（None 表示成功）。

    V16-003：必须使用带 SecretVault 的 RunContext，否则下游 Handle 引用无法解析。
    """
    try:
        vault = get_secret_vault()
    except SecretVaultUnavailable:
        node.status = "BLOCKED"
        node.error_class = "SECRET_VAULT_UNAVAILABLE"
        _event(
            db,
            run.id,
            "security.secret_vault_unavailable",
            {"code": "SECRET_VAULT_UNAVAILABLE"},
            node=node,
            producer="system",
            producer_event_id=f"secret-vault-unavailable:{node.id}",
        )
        return "SECRET_VAULT_UNAVAILABLE"
    ctx = RunContext(
        db,
        run.id,
        graph=graph,
        secrets=_secret_provider(run, secret_provider),
        fixtures=(run.environment_snapshot_json or {}).get("fixtures") or {},
        vault=vault,
        project_id=run.project_id,
    )
    try:
        resolved = ctx.resolve_node_input(node.node_key, node.input_ref or {})
    except VariableResolutionError as exc:
        node.status = "BLOCKED"
        node.error_class = exc.code
        _event(
            db,
            run.id,
            "node.blocked",
            {"reason": str(exc), "code": exc.code},
            node=node,
            producer_event_id=f"node-blocked:{node.id}:{exc.code}",
        )
        return exc.code
    ctx.persist_resolved_input(node, resolved)
    _event(
        db,
        run.id,
        "node.input_resolved",
        {
            "source_refs": [ref.model_dump(mode="json") for ref in resolved.source_refs],
            "secret_keys": resolved.secret_keys,
        },
        node=node,
        producer_event_id=f"node-input-resolved:{node.id}",
    )
    return None


def _legacy_assertions(node: NodeRun) -> list[dict[str, Any]]:
    """兼容 PR #595 前的 workflow：`expected_status` 等价于一条 http_status 断言。"""
    if node.assertions_json:
        return list(node.assertions_json)
    raw = node.input_ref or {}
    assertions: list[dict[str, Any]] = []
    expected_status = raw.get("expected_status")
    if expected_status is not None:
        try:
            expected = int(expected_status)
        except (TypeError, ValueError):
            expected = None
        if expected is not None:
            assertions.append(
                {
                    "assertion_key": "http_status",
                    "oracle_layer": "STD",
                    "oracle_ref": f"workflow:{node.node_key}:expected_status",
                    "type": "http_status",
                    "operator": "eq",
                    "expected": expected,
                    "severity": "P0",
                }
            )
    expect_text = raw.get("expect_text")
    if expect_text:
        assertions.append(
            {
                "assertion_key": "expect_text",
                "oracle_layer": "STD",
                "oracle_ref": f"workflow:{node.node_key}:expect_text",
                "type": "text_contains",
                "operator": "contains",
                "expected": str(expect_text),
                "severity": "P1",
            }
        )
    return assertions


def _map_driver_status(status: str) -> str:
    return {
        "PASSED": "SUCCEEDED",
        "SUCCEEDED": "SUCCEEDED",
        "FAILED": "FAILED",
        "BLOCKED": "BLOCKED",
        "ERROR": "ERROR",
    }.get(str(status).upper(), "ERROR")


def _execution_to_result(node: NodeRun, execution: NodeExecution) -> DriverResult:
    return DriverResult(
        driver_key=node.driver_key or "",
        status=_map_driver_status(execution.status),  # type: ignore[arg-type]
        data=dict(execution.data or {}),
        error_class=execution.error_class,
        error_message=str(execution.detail.get("reason") or execution.error_class or "")[:500],
        duration_ms=int(execution.detail.get("duration_ms") or 0),
        evidence=list(execution.evidence),
    )


def _upload_text_artifact(
    db: Session,
    *,
    run: TestRun,
    node: NodeRun,
    attempt: StepAttempt,
    kind: str,
    payload: Any,
    known_secrets: Iterable[str],
    mime: str = "application/json",
    extra_fields: Iterable[str] = (),
) -> str | None:
    cleaned = evidence_redactor.redact(
        payload,
        extra_sensitive_fields=extra_fields,
        known_secrets=known_secrets,
    )
    content = json.dumps(cleaned, ensure_ascii=False, default=str).encode("utf-8")
    row = put_artifact(
        db,
        project_id=run.project_id,
        run_id=run.id,
        content=content,
        artifact_type=kind,
        mime_type=mime,
        node_run_id=node.id,
        step_attempt_id=attempt.id,
        metadata={"redacted": True, "source": "execution_service"},
        redaction_status="sanitized",
    )
    return row.id


def _upload_binary_artifact(
    db: Session,
    *,
    run: TestRun,
    node: NodeRun,
    attempt: StepAttempt,
    file: EvidenceFile,
    known_secrets: Iterable[str],
    extra_fields: Iterable[str] = (),
) -> str | None:
    if file.artifact_type in TEXT_ARTIFACT_TYPES:
        text = file.content.decode("utf-8", errors="replace")
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = text
        try:
            return _upload_text_artifact(
                db,
                run=run,
                node=node,
                attempt=attempt,
                kind=file.artifact_type,
                payload=parsed,
                known_secrets=known_secrets,
                mime=file.mime_type,
                extra_fields=extra_fields,
            )
        except Exception:
            # Never let a failed redactor or upload fall through to the raw binary store.
            logger.warning("Text evidence rejected during sanitization or storage")
            return None
    if run.source_type == "sports_qa" and file.artifact_type == "trace":
        from app.services.sports_qa_evidence import sanitize_trace
        try:
            sanitized = sanitize_trace(file.content, known_secrets=known_secrets)
            file = file.model_copy(update={"content": sanitized})
            hits = []  # Archive members were individually redacted and scanned.
        except (ValueError, OSError):
            hits = ["trace_sanitization_failed"]
    elif run.source_type == "sports_qa" and file.artifact_type == "screenshot" and file.mime_type == "image/png":
        from app.services.sports_qa_png import scan_png
        try:
            hits = scan_png(file.content, known_secrets=known_secrets)
        except ValueError:
            hits = ["png_validation_failed"]
    else:
        hits = evidence_redactor.scan_bytes(file.content, known_secrets=known_secrets)
    if hits:
        _event(
            db,
            run.id,
            "artifact.rejected",
            {"artifact_type": file.artifact_type, "reason": "secret_scan_hit", "hits": hits},
            node=node,
            attempt=attempt,
            producer_event_id=f"artifact-rejected:{attempt.id}:{file.name}",
        )
        return None
    row = put_artifact(
        db,
        project_id=run.project_id,
        run_id=run.id,
        content=file.content,
        artifact_type=file.artifact_type,
        mime_type=file.mime_type,
        node_run_id=node.id,
        step_attempt_id=attempt.id,
        metadata={
            "redacted": True,
            "source": "driver",
            "name": file.name,
            **(
                evidence_redactor.redact(dict(file.metadata or {}), known_secrets=known_secrets)
                if isinstance(file.metadata, Mapping)
                else {}
            ),
        },
        redaction_status="sanitized",
    )
    return row.id


def persist_execution_evidence(
    db: Session,
    *,
    run: TestRun,
    node: NodeRun,
    attempt: StepAttempt,
    execution: NodeExecution,
    known_secrets: Iterable[str] = (),
) -> list[str]:
    artifact_ids: list[str] = []
    detail = execution.detail or {}
    if detail.get("request"):
        artifact_id = _upload_text_artifact(
            db,
            run=run,
            node=node,
            attempt=attempt,
            kind="request",
            payload=detail["request"],
            known_secrets=known_secrets,
        )
        if artifact_id:
            artifact_ids.append(artifact_id)
    if detail.get("response"):
        artifact_id = _upload_text_artifact(
            db,
            run=run,
            node=node,
            attempt=attempt,
            kind="response",
            payload=detail["response"],
            known_secrets=known_secrets,
        )
        if artifact_id:
            artifact_ids.append(artifact_id)
    if execution.data.get("db"):
        artifact_id = _upload_text_artifact(
            db,
            run=run,
            node=node,
            attempt=attempt,
            kind="db_snapshot",
            payload=execution.data["db"],
            known_secrets=known_secrets,
        )
        if artifact_id:
            artifact_ids.append(artifact_id)
    for file in execution.evidence:
        artifact_id = _upload_binary_artifact(
            db,
            run=run,
            node=node,
            attempt=attempt,
            file=file,
            known_secrets=known_secrets,
        )
        if artifact_id:
            artifact_ids.append(artifact_id)
        else:
            execution.detail.setdefault("evidence_errors", []).append("ARTIFACT_NOT_PERSISTED")
            if execution.status == "PASSED":
                execution.status = "BLOCKED"
                execution.error_class = "EVIDENCE_NOT_PERSISTED"
    if run.source_type == "sports_qa":
        # put_artifact's legacy path does not persist its redaction_status argument.
        # These bytes have already passed the redactors above; scope the projection
        # repair to sports rather than changing historical projects' artifact state.
        from app.aiqe.models.artifact import RunArtifact
        for artifact_id in artifact_ids:
            artifact = db.get(RunArtifact, artifact_id)
            if artifact is not None:
                artifact.redaction_status = "sanitized"
        db.flush()
    return artifact_ids


def _emit_security_denials(
    db: Session,
    *,
    run: TestRun,
    node: NodeRun,
    attempt: StepAttempt | None,
    execution: NodeExecution,
) -> None:
    """V16-002：把浏览器请求链拦截写入 RunEvent（不含敏感 header/query）。"""
    raw = (execution.detail or {}).get("security_denials") or (
        execution.data or {}
    ).get("security_denials")
    if not isinstance(raw, list) or not raw:
        return
    safe = evidence_redactor.redact(list(raw)[:20], known_secrets=[])
    _event(
        db,
        run.id,
        "security.ssrf_blocked",
        {
            "count": len(raw),
            "truncated": len(raw) > 20,
            "denials": safe,
            "node_key": node.node_key,
            "driver": node.driver_key,
        },
        node=node,
        attempt=attempt,
        producer="system",
        producer_event_id=f"ssrf-blocked:{node.id}:{attempt.id if attempt else 'no-attempt'}",
    )

    try:
        from app.aiqe.observability.metrics import metrics

        metrics.inc("aiqe_ssrf_blocked_total", {"project_id": run.project_id, "driver": node.driver_key})
    except Exception:
        logger.debug("Browser denial metric unavailable")


def finalize_node(
    db: Session,
    *,
    run: TestRun,
    node: NodeRun,
    graph: Mapping[str, Any],
    execution: NodeExecution,
    attempt: StepAttempt | None,
    ctx: RunContext,
    fencing_token: int | None = None,
    known_secrets: Iterable[str] = (),
    artifact_ids: list[str] | None = None,
) -> dict[str, Any]:
    """断言 → outputs → evidence → 状态收口（in-process / external 共用）。

    V16-003：``ctx`` 必须是由 ExecutionContext 注入的统一 RunContext
    （携带 SecretVault + Handle resolver），禁止在此重建普通 RunContext。
    """
    if attempt is None:
        attempt = _latest_attempt(db, node)
    if attempt is None:
        attempt = StepAttempt(
            node_run_id=node.id,
            step_key=node.node_key,
            attempt_no=max(1, int(node.attempt_count or 1)),
            status="RUNNING",
            started_at=_now(),
        )
        db.add(attempt)
        db.flush()
    result = _execution_to_result(node, execution)
    declarations = _legacy_assertions(node)
    assertion_status: str = assertion_service.NOT_EVALUATED
    outcomes: list[assertion_service.AssertionOutcome] = []
    try:
        assertion_status, outcomes = assertion_service.evaluate_and_persist(
            db,
            node=node,
            attempt=attempt,
            result=result,
            declared=declarations,
            known_secrets=known_secrets,
        )
    except assertion_service.AssertionConfigError as exc:
        # 配置错误是 ERROR，不是业务 FAIL；断言结果落一条 ERROR 记录。
        logger.warning("assertion config error on %s: %s", node.node_key, exc)
        assertion_status = assertion_service.ERROR
        outcomes = []
        assertion_service.persist_outcomes(
            db,
            attempt,
            [
                assertion_service.AssertionOutcome(
                    assertion_key="assertion_config",
                    type="config",
                    oracle_layer="STD",
                    oracle_ref="assertion:config",
                    status=assertion_service.ERROR,
                    actual=None,
                    error=str(exc)[:500],
                )
            ],
            known_secrets=known_secrets,
        )
    if artifact_ids:
        for row in attempt.assertion_results:
            if row.artifact_refs_json:
                continue
            row.artifact_refs_json = list(artifact_ids)
            row.evidence_refs_json = list(artifact_ids)
        db.flush()

    outputs: dict[str, Any] = {}
    output_error = ""
    outputs_spec = dict(node.outputs_spec_json or {})
    if outputs_spec:
        try:
            outputs = ctx.capture_node_outputs(
                node, result, outputs_spec, node.output_schema_json
            )
        except (SecretLeakError, SecretHandleError, SecretVaultUnavailable) as exc:
            # V16-003：Vault/分类失败必须 fail closed，不允许退回明文落库。
            output_error = "SECRET_PERSISTENCE_BLOCKED"
            node.error_class = output_error
            _event(
                db,
                run.id,
                "security.secret_persistence_blocked",
                {"code": output_error, "error_type": type(exc).__name__},
                node=node,
                attempt=attempt,
                producer="system",
                producer_event_id=f"secret-persistence-blocked:{attempt.id}",
            )
        except VariableResolutionError as exc:
            output_error = exc.code
            node.error_class = exc.code
            _event(
                db,
                run.id,
                "node.output_mismatch",
                {"code": exc.code, "reason": str(exc)},
                node=node,
                attempt=attempt,
                producer_event_id=f"node-output-mismatch:{attempt.id}",
            )
    elif node.output_schema_json:
        # 没有 outputs 映射但声明了 schema 时，以 data 作为输出整体校验。
        try:
            outputs = ctx.capture_node_outputs(
                node, result, {"data": "$.data"}, node.output_schema_json
            )
        except (SecretLeakError, SecretHandleError, SecretVaultUnavailable) as exc:
            output_error = "SECRET_PERSISTENCE_BLOCKED"
            node.error_class = output_error
            _event(
                db,
                run.id,
                "security.secret_persistence_blocked",
                {"code": output_error, "error_type": type(exc).__name__},
                node=node,
                attempt=attempt,
                producer="system",
                producer_event_id=f"secret-persistence-blocked:{attempt.id}",
            )
        except VariableResolutionError as exc:
            output_error = exc.code
            node.error_class = exc.code

    driver_status = execution.status.upper()
    if output_error:
        node_status = "BLOCKED"
    elif driver_status in {"BLOCKED", "ERROR", "FAILED"}:
        node_status = driver_status
    elif assertion_status == assertion_service.PASS:
        node_status = "PASSED"
    elif assertion_status == assertion_service.FAIL:
        node_status = "FAILED"
    elif assertion_status == assertion_service.ERROR:
        node_status = "ERROR"
    elif not declarations:
        # V16-009：只有 SETUP/CLEANUP/OBSERVE 允许无断言通过；
        # BUSINESS 节点没有业务 Oracle 时不得 PASS（也不得用 Driver 成功冒充业务成功）。
        category = node_category(
            graph_node_by_key(graph, node.node_key), driver=node.driver_key
        )
        if category == CATEGORY_BUSINESS:
            node_status = "BLOCKED"
            node.error_class = "NO_BUSINESS_ORACLE"
            _event(
                db,
                run.id,
                "node.business_oracle_missing",
                {"code": "NO_BUSINESS_ORACLE", "category": category},
                node=node,
                attempt=attempt,
                producer="system",
                producer_event_id=f"business-oracle-missing:{attempt.id}",
            )
        else:
            node_status = "PASSED"
    else:
        node_status = "BLOCKED"

    # 断言失败要给可分类错误码（driver 成功但业务断言失败时不能留空）。
    if not node.error_class:
        if execution.error_class and driver_status in {"BLOCKED", "ERROR", "FAILED"}:
            node.error_class = execution.error_class
        elif node_status == "FAILED" and declarations:
            has_http_status = any(
                str(item.get("type")) == "http_status" for item in declarations
            )
            node.error_class = "STATUS_MISMATCH" if has_http_status else "ASSERTION_FAILED"
        elif node_status == "BLOCKED" and declarations:
            node.error_class = "ASSERTION_BLOCKED"
        elif node_status == "ERROR" and declarations:
            node.error_class = "ASSERTION_ERROR"

    dag_scheduler.complete_node(
        db,
        run.id,
        node.node_key,
        node_status,
        dict(graph),
        error_class=(node.error_class or execution.error_class or None),
        outputs=outputs,
        fencing_token=fencing_token,
    )
    _emit_security_denials(
        db, run=run, node=node, attempt=attempt, execution=execution
    )
    _event(
        db,
        run.id,
        "node.completed",
        {
            "status": node_status,
            "driver_status": execution.status,
            "assertion_status": assertion_status,
            "assertion_count": len(outcomes),
            "output_keys": sorted(outputs),
            "error_class": node.error_class or execution.error_class,
            "artifact_ids": list(artifact_ids or []),
        },
        node=node,
        attempt=attempt,
        producer_event_id=f"node-completed:{attempt.id}",
    )
    attempt.status = node_status
    attempt.finished_at = attempt.finished_at or _now()
    # V16-003：attempt 摘要同样只写脱敏值（Handle 引用原样保留，明文一律 ***）。
    attempt.output_summary_json = dict(evidence_redactor.redact(dict(outputs or {})))
    db.flush()
    return {
        "node_key": node.node_key,
        "node_status": node_status,
        "status": node_status,
        "error_class": node.error_class or execution.error_class,
        "assertion_status": assertion_status,
        "assertions": [
            {
                "assertion_key": item.assertion_key,
                "status": item.status,
                "actual": item.actual,
                "expected": item.expected,
                "error": item.error,
            }
            for item in outcomes
        ],
        "outputs": outputs,
        "artifacts": list(artifact_ids or []),
    }


def _advance_run(db: Session, run: TestRun, graph: Mapping[str, Any]) -> None:
    """节点完成后推进 DAG：解析下游输入并派发新 Job。"""
    if run.status != "RUNNING":
        return
    from app.aiqe.services.execution_dispatcher import enqueue_node_run

    def prepare(row: NodeRun) -> str | None:
        return prepare_node(db, run, row, graph)

    def dispatch(row: NodeRun) -> None:
        job = enqueue_node_run(db, row, graph=dict(graph))
        _event(
            db,
            run.id,
            "job.dispatched",
            {
                "job_id": job.id,
                "node_key": row.node_key,
                "driver": row.driver_key,
                "attempt": job.attempt,
            },
            node=row,
            producer_event_id=f"job-dispatched:{row.id}:{job.id}",
        )

    try:
        dag_scheduler.schedule(db, run.id, dict(graph), dispatch=dispatch, prepare=prepare)
    except Exception:
        logger.exception("advance run %s failed", run.id)
        if run.status == "RUNNING":
            from app.aiqe.services.run_state import apply_transition

            apply_transition(run, "ERROR")
        raise


def _block_node_for_policy(
    db: Session,
    *,
    job: Any,
    run: TestRun,
    node: NodeRun,
    graph: Mapping[str, Any],
    attempt: StepAttempt | None,
    policy: TargetPolicy,
    fencing_token: int | None = None,
) -> dict[str, Any]:
    """V16-001：策略非 ALLOW 时收口为 BLOCKED，且不创建任何 Driver。

    - 记录决策、策略版本、hash、拒绝原因（不含客户端原始配置）；
    - 安全事件按决策分类；
    - 走统一 DAG 收口，阻断下游并计算 Run 终态。
    """
    code = {
        PolicyDecision.DENY: "TARGET_POLICY_DENIED",
        PolicyDecision.UNAVAILABLE: "TARGET_POLICY_UNAVAILABLE",
        PolicyDecision.MISSING_BINDING: "TARGET_POLICY_MISSING_BINDING",
    }.get(policy.decision, "TARGET_POLICY_DENIED")
    event_type = {
        PolicyDecision.DENY: "security.target_policy_denied",
        PolicyDecision.UNAVAILABLE: "security.target_policy_unavailable",
        PolicyDecision.MISSING_BINDING: "security.target_policy_missing_binding",
    }.get(policy.decision, "security.target_policy_denied")
    try:
        from app.aiqe.observability.metrics import metrics

        if policy.decision is PolicyDecision.DENY:
            metrics.inc("aiqe_target_policy_denied_total", {"project_id": run.project_id})
        elif policy.decision is PolicyDecision.UNAVAILABLE:
            metrics.inc(
                "aiqe_target_policy_unavailable_total", {"project_id": run.project_id}
            )
    except Exception:
        logger.debug("Target decision metric unavailable")
    snapshot = policy.snapshot()
    node.output_ref = {**(node.output_ref or {}), "policy": snapshot}
    if attempt is not None:
        attempt.error_json = {
            "code": code,
            "decision": policy.decision.value,
            "reason_code": policy.reason_code,
            "policy_hash": policy.policy_hash,
            "policy_version": policy.version,
        }
        attempt.finished_at = _now()
        attempt.status = "BLOCKED"
    _event(
        db,
        run.id,
        event_type,
        {
            "code": code,
            "decision": policy.decision.value,
            "reason_code": policy.reason_code,
            "policy_id": policy.policy_id,
            "policy_version": policy.version,
            "policy_hash": policy.policy_hash,
            "project_id": policy.project_id,
            "environment_id": policy.environment_id,
            "node_key": node.node_key,
            "driver": node.driver_key,
        },
        node=node,
        attempt=attempt,
        producer="system",
        producer_event_id=f"policy-blocked:{node.id}:{code}",
    )
    dag_scheduler.complete_node(
        db,
        run.id,
        node.node_key,
        "BLOCKED",
        dict(graph),
        error_class=code,
        outputs={"policy": snapshot},
        fencing_token=fencing_token,
    )
    job.status = "failed"
    job.error_message = f"{code}: {policy.reason_code or policy.deny_reason}".strip()[:500]
    job.result_json = json.dumps(
        {
            "node_key": node.node_key,
            "status": "BLOCKED",
            "error_class": code,
            "policy": snapshot,
        },
        ensure_ascii=False,
        default=str,
    )[:20000]
    job.summary = f"{node.node_key}:BLOCKED:{code}"
    job.finished_at = _now()
    db.commit()
    return {
        "job_id": job.id,
        "run_id": run.id,
        "node": node.node_key,
        "node_status": "BLOCKED",
        "status": "BLOCKED",
        "error_class": code,
        "policy_decision": policy.decision.value,
    }


def execute_inprocess_job(db: Session, job_id: int) -> dict[str, Any]:
    """进程内执行一个 AIQE ExecutionJob（HTTP 节点）。"""
    from app.models.execution_job import ExecutionJob

    job = db.get(ExecutionJob, job_id)
    if job is None or job.status != "running":
        return {"job_id": job_id, "skipped": True}
    payload = json.loads(job.payload_json or "{}")
    run = db.get(TestRun, str(payload.get("run_id") or ""))
    node = db.get(NodeRun, str(payload.get("node_run_id") or ""))
    if run is None or node is None:
        job.status = "failed"
        job.error_message = "run/node not found"
        job.finished_at = _now()
        db.commit()
        return {"job_id": job_id, "status": "failed", "reason": "missing run/node"}
    graph = dict(payload.get("graph") or {"nodes": [{"key": node.node_key}], "edges": []})
    from app.aiqe.services.job_consumer import INPROCESS_DRIVERS

    if str(node.driver_key or "").lower() not in INPROCESS_DRIVERS:
        # AUD-005：进程内消费者不得假装执行浏览器/真机节点。
        node.status = "BLOCKED"
        node.error_class = "PREFLIGHT_BLOCKED"
        node.output_ref = {
            **(node.output_ref or {}),
            "preflight": {
                "code": "PREFLIGHT_BLOCKED",
                "blockers": [
                    {
                        "code": "NO_CAPABLE_RUNNER",
                        "driver": node.driver_key,
                    }
                ],
            },
        }
        job.status = "failed"
        job.error_message = "PREFLIGHT_BLOCKED: NO_CAPABLE_RUNNER"
        job.finished_at = _now()
        _event(
            db,
            run.id,
            "node.blocked",
            {"code": "PREFLIGHT_BLOCKED", "driver": node.driver_key},
            node=node,
            producer_event_id=f"node-preflight-blocked:{node.id}",
        )
        db.commit()
        return {
            "job_id": job_id,
            "run_id": run.id,
            "node": node.node_key,
            "node_status": "BLOCKED",
            "error_class": "PREFLIGHT_BLOCKED",
        }
    if node.status == "READY":
        dag_scheduler.mark_running(db, run.id, node.node_key)
    attempt = _latest_attempt(db, node)
    _event(
        db,
        run.id,
        "node.started",
        {"driver": node.driver_key},
        node=node,
        attempt=attempt,
        producer_event_id=f"node-started:{attempt.id if attempt else node.id}",
    )

    # 解析输入（含 secret；secret 只在内存中）。
    try:
        vault = get_secret_vault()
    except SecretVaultUnavailable as exc:
        node.status = "BLOCKED"
        node.error_class = "SECRET_VAULT_UNAVAILABLE"
        _event(
            db,
            run.id,
            "security.secret_vault_unavailable",
            {"code": "SECRET_VAULT_UNAVAILABLE", "error_type": type(exc).__name__},
            node=node,
            attempt=attempt,
            producer="system",
            producer_event_id=f"secret-vault-unavailable:{node.id}",
        )
        job.status = "failed"
        job.error_message = "SECRET_VAULT_UNAVAILABLE"
        job.finished_at = _now()
        db.commit()
        return {
            "job_id": job_id,
            "run_id": run.id,
            "node": node.node_key,
            "status": "BLOCKED",
            "error_class": "SECRET_VAULT_UNAVAILABLE",
        }
    ctx = RunContext(
        db,
        run.id,
        graph=graph,
        secrets=_secret_provider(run),
        fixtures=(run.environment_snapshot_json or {}).get("fixtures") or {},
        vault=vault,
        project_id=run.project_id,
    )
    try:
        resolved = ctx.resolve_node_input(node.node_key, node.input_ref or {})
    except VariableResolutionError as exc:
        node.status = "BLOCKED"
        node.error_class = exc.code
        _event(
            db,
            run.id,
            "node.blocked",
            {"code": exc.code, "reason": str(exc)},
            node=node,
            attempt=attempt,
            producer_event_id=f"node-blocked:{node.id}:{exc.code}",
        )
        job.status = "failed"
        job.error_message = exc.code
        job.finished_at = _now()
        db.commit()
        return {"job_id": job_id, "run_id": run.id, "node": node.node_key, "status": "BLOCKED", "error_class": exc.code}

    # V16-001：策略必须在创建任何 Driver 之前解析；非 ALLOW 一律 BLOCKED，
    # 不存在“没有策略就走 legacy executor”的降级分支。
    policy_context = resolve_execution_policy(db, run, node)
    node.output_ref = {**(node.output_ref or {}), "policy": policy_context.snapshot()}
    # V16-005：fencing token 来自本次 claim（job.attempt 单调递增）。
    fencing_token = int(node.fencing_token or job.attempt or 0) or None
    if policy_context.decision is not PolicyDecision.ALLOW:
        return _block_node_for_policy(
            db,
            job=job,
            run=run,
            node=node,
            graph=graph,
            attempt=attempt,
            policy=policy_context,
            fencing_token=fencing_token,
        )
    execution = execute_node(
        node,
        policy_context=policy_context,
        input_override=dict(resolved.values),
        db_engine=readonly_db_engine(),
        db=db,
    )
    known_secrets = list(ctx.last_secret_values)
    outputs_spec_for_secrets = dict(node.outputs_spec_json or {})
    if outputs_spec_for_secrets:
        # V16-003：Driver 动态返回的 token/cookie 也必须在证据落库前纳入脱敏集合。
        known_secrets.extend(
            ctx.preview_secret_values(
                execution, outputs_spec_for_secrets, node.output_schema_json
            )
        )
        known_secrets = sorted({value for value in known_secrets if value})
    from app.aiqe.security.log_redaction import register_known_secrets, reset_known_secrets

    log_token = register_known_secrets(known_secrets)
    try:
        artifact_ids = persist_execution_evidence(
            db,
            run=run,
            node=node,
            attempt=attempt,  # type: ignore[arg-type]
            execution=execution,
            known_secrets=known_secrets,
        ) if attempt is not None else []
        summary = finalize_node(
            db,
            run=run,
            node=node,
            graph=graph,
            execution=execution,
            attempt=attempt,
            ctx=ctx,
            known_secrets=known_secrets,
            artifact_ids=artifact_ids,
        )
        job.status = "success" if summary["status"] == "PASSED" else "failed"
        safe_result = evidence_redactor.redact(
            {
                "detail": execution.detail,
                "data": execution.data,
                "summary": summary,
            },
            known_secrets=list(known_secrets),
        )
        job.result_json = json.dumps(
            safe_result,
            ensure_ascii=False,
            default=str,
        )[:20000]
        job.summary = f"{node.node_key}:{summary['status']}"
        job.error_message = node.error_class or execution.error_class
        job.finished_at = _now()
        _advance_run(db, run, graph)
        _cleanup_terminal_run_secrets(db, run, vault=vault)
        db.commit()
        return {"job_id": job_id, "run_id": run.id, **summary}
    finally:
        reset_known_secrets(log_token)


def _cleanup_terminal_run_secrets(
    db: Session, run: TestRun, *, vault: SecretVault | None = None
) -> int:
    """V16-003 §11：Run 终态后撤销临时 Secret Handle 并逐出 Vault 明文。"""
    if str(run.status or "") not in {"COMPLETED", "BLOCKED", "CANCELED", "ERROR"}:
        return 0
    try:
        return revoke_run_handles(db, run.id, vault=vault)
    except Exception:  # 清理失败不得吞掉执行结论，但必须留痕
        logger.exception("revoke run secrets failed: %s", run.id)
        return 0


def policy_gate_for_external_runner(db: Session, job_id: int) -> dict[str, Any]:
    """V16-001：外部 Runner 拉取载荷前必须由服务端重新解析策略。

    - 非 ALLOW：立即把节点/Job 收口为 BLOCKED 并返回不可执行原因；
    - ALLOW：返回策略快照（Runner 侧仍按该快照做目标校验，服务端在 report 时再校验一次）。
    """
    from app.models.execution_job import ExecutionJob

    job = db.get(ExecutionJob, job_id)
    if job is None:
        return {"allowed": False, "code": "JOB_NOT_FOUND", "policy": None}
    try:
        payload = json.loads(job.payload_json or "{}")
    except (TypeError, ValueError):
        payload = {}
    run = db.get(TestRun, str(payload.get("run_id") or ""))
    node = db.get(NodeRun, str(payload.get("node_run_id") or ""))
    if run is None or node is None:
        return {"allowed": False, "code": "RUN_OR_NODE_MISSING", "policy": None}
    graph = dict(payload.get("graph") or {"nodes": [{"key": node.node_key}], "edges": []})
    attempt = _latest_attempt(db, node)
    policy = resolve_execution_policy(db, run, node)
    node.output_ref = {**(node.output_ref or {}), "policy": policy.snapshot()}
    if policy.decision is not PolicyDecision.ALLOW:
        result = _block_node_for_policy(
            db,
            job=job,
            run=run,
            node=node,
            graph=graph,
            attempt=attempt,
            policy=policy,
            fencing_token=int(job.attempt or 0) or None,
        )
        return {
            "allowed": False,
            "code": result["error_class"],
            "policy": policy.snapshot(),
            "status": "BLOCKED",
        }
    if run.source_type == "sports_qa":
        from app.services.sports_qa_recovery import claim_attempt

        claim_attempt(db, run, node, job)
    db.commit()
    return {"allowed": True, "code": None, "policy": policy.snapshot(), "status": "RUNNING"}


def complete_from_external_report(
    db: Session,
    *,
    job_id: int,
    status: str,
    result: Mapping[str, Any] | None = None,
    error_message: str = "",
    fencing_token: int | None = None,
    node_id: str | None = None,
) -> dict[str, Any]:
    """外部 Runner 上报后走同一断言/证据/状态收口。

    V16-005：上报必须携带 fencing token；条件更新 rowcount=0 或 token 落后时
    拒绝迟到结果（旧 Worker 不能覆盖新结果）。
    """
    from app.aiqe.services import lease
    from app.models.execution_job import ExecutionJob

    job = db.get(ExecutionJob, job_id)
    if job is None:
        return {"skipped": True, "reason": "job missing"}
    payload = json.loads(job.payload_json or "{}")
    run = db.get(TestRun, str(payload.get("run_id") or ""))
    node = db.get(NodeRun, str(payload.get("node_run_id") or ""))
    if run is None or node is None:
        return {"skipped": True, "reason": "node/run missing"}
    if fencing_token is None:
        return {
            "skipped": True,
            "reason": "FENCING_TOKEN_REQUIRED",
            "node_status": node.status,
        }
    try:
        lease.fenced_job_write(
            db,
            job_id=job.id,
            node_id=str(node_id or job.node_id or ""),
            attempt=int(fencing_token),
            now=_now(),
        )
        lease.assert_current(
            db,
            node_run_id=node.id,
            fencing_token=int(fencing_token),
            job_expires_at=job.lease_expires_at,
            job_id=job.id,
            now=_now(),
        )
    except lease.JobAlreadyTerminal as exc:
        return {
            "job_id": job.id,
            "skipped": True,
            "reason": "JOB_ALREADY_TERMINAL",
            "job_status": exc.status,
            "node_status": node.status,
        }
    except lease.StaleLeaseError as exc:
        try:
            from app.aiqe.observability.metrics import metrics

            metrics.inc("aiqe_job_fencing_rejected_total", {"project_id": run.project_id})
        except Exception:
            logger.debug("Fencing rejection metric unavailable")
        _event(
            db,
            run.id,
            "security.fencing_rejected",
            {
                "code": exc.code,
                "job_id": job.id,
                "fencing_token": int(fencing_token),
                "current_token": exc.current_token,
            },
            node=node,
            attempt=_latest_attempt(db, node),
            producer="system",
            producer_event_id=f"fencing-rejected:{job.id}:{fencing_token}",
        )
        db.commit()
        return {
            "job_id": job.id,
            "skipped": True,
            "reason": "STALE_LEASE",
            "node_status": node.status,
        }
    except lease.LeaseExpired as exc:
        try:
            from app.aiqe.observability.metrics import metrics

            metrics.inc("aiqe_job_lease_expired_total", {"project_id": run.project_id})
        except Exception:
            logger.debug("Lease expiry metric unavailable")
        _event(
            db,
            run.id,
            "security.lease_expired",
            {"code": exc.code, "job_id": job.id, "expires_at": str(exc.expires_at)},
            node=node,
            attempt=_latest_attempt(db, node),
            producer="system",
            producer_event_id=f"lease-expired:{job.id}",
        )
        db.commit()
        return {
            "job_id": job.id,
            "skipped": True,
            "reason": "LEASE_EXPIRED",
            "node_status": node.status,
        }
    graph = dict(payload.get("graph") or {"nodes": [{"key": node.node_key}], "edges": []})
    if node.status == "READY":
        dag_scheduler.mark_running(db, run.id, node.node_key)
    attempt = _latest_attempt(db, node)
    # V16-001：外部 Runner 的上报同样受服务端策略约束；非 ALLOW 时伪造的
    # PASSED 上报也必须收口为 BLOCKED（策略是服务端不变量，不是 Runner 的自觉）。
    policy_context = resolve_execution_policy(db, run, node)
    node.output_ref = {**(node.output_ref or {}), "policy": policy_context.snapshot()}
    if policy_context.decision is not PolicyDecision.ALLOW:
        return _block_node_for_policy(
            db,
            job=job,
            run=run,
            node=node,
            graph=graph,
            attempt=attempt,
            policy=policy_context,
            fencing_token=int(fencing_token),
        )
    reported = dict(result or {})
    passed = str(reported.get("status") or status).lower() in {
        "completed",
        "success",
        "passed",
        "pass",
        "ok",
        "succeeded",
    }
    data = reported.get("data") if isinstance(reported.get("data"), Mapping) else {}
    if not data:
        data = {
            key: value
            for key, value in reported.items()
            if key
            not in {
                "status",
                "error_class",
                "error_message",
                "driver_result",
                "evidence",
            }
        }
    driver_status = str(reported.get("driver_status") or "").upper()
    if driver_status not in {"SUCCEEDED", "FAILED", "BLOCKED", "ERROR"}:
        driver_status = "SUCCEEDED" if passed else "FAILED"
    error_class = str(reported.get("error_class") or (error_message or "")).strip()[:80]
    execution = NodeExecution(
        status={
            "SUCCEEDED": "PASSED",
            "FAILED": "FAILED",
            "BLOCKED": "BLOCKED",
            "ERROR": "ERROR",
        }[driver_status],
        error_class=error_class,
        detail=dict(reported),
        data=dict(data),
        evidence=[],
    )
    if run.source_type == "sports_qa":
        # Sports uses the existing external protocol but requires persisted screenshot/trace bytes.
        # Other projects retain their existing report interpretation.
        from app.services.sports_qa_evidence import bundle_files
        from app.services.execution_evidence_store import EvidenceStoreError

        execution.detail = dict(reported.get("detail") or {})
        try:
            execution.evidence = bundle_files(job.id, int(fencing_token))
        except (EvidenceStoreError, OSError, KeyError):
            execution.status = "BLOCKED"
            execution.error_class = "SPORTS_EVIDENCE_CORRUPTED"
    known_secrets: list[str] = []
    try:
        vault = get_secret_vault()
    except SecretVaultUnavailable:
        node.status = "BLOCKED"
        node.error_class = "SECRET_VAULT_UNAVAILABLE"
        _event(
            db,
            run.id,
            "security.secret_vault_unavailable",
            {"code": "SECRET_VAULT_UNAVAILABLE"},
            node=node,
            attempt=attempt,
            producer="system",
            producer_event_id=f"secret-vault-unavailable:{node.id}",
        )
        job.status = "failed"
        job.error_message = "SECRET_VAULT_UNAVAILABLE"
        job.finished_at = _now()
        db.commit()
        return {
            "job_id": job_id,
            "run_id": run.id,
            "node": node.node_key,
            "node_status": "BLOCKED",
            "status": "BLOCKED",
            "error_class": "SECRET_VAULT_UNAVAILABLE",
        }
    ctx = RunContext(
        db,
        run.id,
        graph=graph,
        secrets=_secret_provider(run),
        fixtures=(run.environment_snapshot_json or {}).get("fixtures") or {},
        vault=vault,
        project_id=run.project_id,
    )
    artifact_ids = persist_execution_evidence(
        db,
        run=run,
        node=node,
        attempt=attempt,  # type: ignore[arg-type]
        execution=execution,
        known_secrets=known_secrets,
    ) if attempt is not None else []
    summary = finalize_node(
        db,
        run=run,
        node=node,
        graph=graph,
        execution=execution,
        attempt=attempt,
        ctx=ctx,
        fencing_token=fencing_token,
        known_secrets=known_secrets,
        artifact_ids=artifact_ids,
    )
    _event(
        db,
        run.id,
        "node.reported",
        {
            "reported_status": status,
            "driver_status": driver_status,
            "error_class": error_class,
            "status": summary["status"],
        },
        node=node,
        attempt=attempt,
        producer_event_id=f"node-reported:{job_id}:{status}",
    )
    job.status = "success" if summary["status"] == "PASSED" else "failed"
    job.summary = f"{node.node_key}:{summary['status']}"
    job.error_message = (node.error_class or execution.error_class or "")[:500]
    result_payload = {"detail": execution.detail, "data": execution.data, "summary": summary}
    if run.source_type == "sports_qa":
        # Keep structured diagnostics valid; slicing serialized network logs
        # previously produced invalid JSON and hid the browser's actual error.
        result_payload = {"detail": {
            key: execution.detail[key] for key in (
                "url", "title", "error_message", "security_denials", "evidence_errors", "sports_evidence_errors",
                "runtime_provenance", "comparison", "admin_session_cleanup", "user_session_cleanup", "news_mapping", "login_method",
                "sync_observations", "search_results", "account_scope",
                "business_error", "failure_stage", "resource_observations",
                "public_selection", "public_comparison", "transport_error",
                "evidence_upload_error",
                "initial_error",
            ) if key in execution.detail
        }, "summary": summary}
        if attempt is not None and execution.detail.get("error_message"):
            attempt.error_json = {**(attempt.error_json or {}), "message": execution.detail["error_message"]}
    serialized_result = json.dumps(
        evidence_redactor.redact(
            result_payload,
            known_secrets=list(known_secrets),
        ),
        ensure_ascii=False,
        default=str,
    )
    job.result_json = serialized_result if run.source_type == "sports_qa" else serialized_result[:20000]
    job.finished_at = _now()
    _advance_run(db, run, graph)
    _cleanup_terminal_run_secrets(db, run, vault=vault)
    db.commit()
    return {"job_id": job_id, "run_id": run.id, **summary}


# ── 只读 DB engine（供 DB-RO Driver 使用）──────────────────────────────
_DB_ENGINE = None


def readonly_db_engine():
    global _DB_ENGINE
    if _DB_ENGINE is not None:
        return _DB_ENGINE
    url = str(settings.aiqe_db_readonly_url or "").strip()
    if not url:
        return None
    _DB_ENGINE = create_engine(url, pool_pre_ping=True)
    return _DB_ENGINE


def resolve_node_input_for_dispatch(
    db: Session,
    run: TestRun,
    node: NodeRun,
    graph: Mapping[str, Any],
) -> str | None:
    """调度前解析输入；失败返回错误码。"""
    return prepare_node(db, run, node, graph)
