"""执行节点任务协议（Batch 258 / B1-4）。

控制面只登记与调度：任务由本地节点用 `X-AI-Agent-Token` 认领、心跳、上报结果。
平台自身不执行浏览器/模型，也不保存被测系统凭据（ADR-0026 / 09 方案 §3.1）。

路由注册顺序（cameltv-bug-guard 铁律）：静态段 `/claim`、`/reclaim-stale`、`/node-status`
必须先于 `/{job_id}`，否则被路径参数抢匹配 → `"claim"` 解析 int 失败 → 422。
"""
from __future__ import annotations

from typing import Any, cast

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import CurrentUser, require_permission
from app.schemas.common import R
from app.services import (
    ai_agent_service,
    evidence_bundle_service,
    execution_evidence_store,
    execution_job_service,
)

router = APIRouter(prefix="/execution-jobs", tags=["Execution Jobs"])


class JobCreateRequest(BaseModel):
    kind: str = Field(min_length=2, max_length=16)
    case_refs: list[str] = Field(default_factory=list)
    env_ref: str = Field(default="", max_length=255)
    timeout_seconds: int = Field(default=1800, ge=1, le=86400)
    payload: dict = Field(default_factory=dict)


class NodeRequest(BaseModel):
    node_id: str = Field(min_length=1, max_length=64)


class ReportRequest(NodeRequest):
    status: str = Field(min_length=1, max_length=20)
    summary: str = ""
    result: dict = Field(default_factory=dict)
    evidence_bundle_id: int | None = None
    error_message: str = ""
    #: V16-005：写结果必须携带 fencing token（= 认领时的 attempt），迟到结果会被拒绝。
    fencing_token: int | None = Field(default=None, ge=1)


def _project_id(current: CurrentUser) -> int:
    if not current.project_id:
        raise HTTPException(400, "缺少当前项目上下文")
    return current.project_id


def _node_scope(
    node_id: str,
    x_ai_agent_token: str | None,
    db: Session,
) -> int:
    """节点身份必须由节点令牌证明；令牌即项目作用域，因此跨项目认领在结构上不成立。"""
    if not x_ai_agent_token:
        raise HTTPException(401, "缺少 X-AI-Agent-Token")
    token = ai_agent_service.verify_agent_token(db, x_ai_agent_token)
    if token is None:
        raise HTTPException(401, "无效或已撤销的节点令牌")
    if token.agent_id != node_id:
        raise HTTPException(403, "节点令牌与 node_id 不匹配")
    return token.project_id


def _is_aiqe_job(job) -> bool:
    import json

    try:
        payload = json.loads(job.payload_json or "{}")
    except (TypeError, ValueError):
        return False
    return bool(payload.get("node_run_id"))


@router.post("", response_model=R[dict], summary="登记执行任务（控制面只登记，不执行）")
def create_job(
    body: JobCreateRequest,
    current: CurrentUser = Depends(require_permission("execution:manage")),
    db: Session = Depends(get_db),
):
    job = execution_job_service.create_job(
        db,
        project_id=_project_id(current),
        kind=body.kind,
        case_refs=body.case_refs,
        env_ref=body.env_ref,
        timeout_seconds=body.timeout_seconds,
        payload=body.payload,
    )
    return R.ok(execution_job_service.job_dict(job))


@router.get("", response_model=R[dict], summary="执行任务列表")
def list_jobs(
    status: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current: CurrentUser = Depends(require_permission("execution:view")),
    db: Session = Depends(get_db),
):
    rows, total = execution_job_service.list_jobs(
        db, project_id=_project_id(current), status=status, kind=kind, page=page, page_size=page_size
    )
    return R.ok(
        {
            "items": [execution_job_service.job_dict(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    )


@router.post("/claim", response_model=R[dict], summary="节点认领任务")
def claim_job(
    body: NodeRequest,
    x_ai_agent_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    scope = _node_scope(body.node_id, x_ai_agent_token, db)
    job = execution_job_service.claim_job(db, node_id=body.node_id, project_id=scope)
    return R.ok(execution_job_service.job_dict(job) if job else None)


@router.post("/reclaim-stale", response_model=R[dict], summary="回收失联租约（任务回 pending）")
def reclaim_stale(
    current: CurrentUser = Depends(require_permission("execution:manage")),
    db: Session = Depends(get_db),
):
    _project_id(current)
    return R.ok({"reclaimed": execution_job_service.reclaim_stale(db)})


@router.get("/node-status", response_model=R[dict], summary="执行节点与队列状态（B1-6 数据源）")
def node_status(
    current: CurrentUser = Depends(require_permission("execution:view")),
    db: Session = Depends(get_db),
):
    project_id = _project_id(current)
    return R.ok(
        {
            **execution_job_service.node_status(db, project_id=project_id),
            "nodes": execution_job_service.list_nodes(db, project_id=project_id),
        }
    )


@router.get("/{job_id}", response_model=R[dict], summary="执行任务详情")
def get_job(
    job_id: int,
    current: CurrentUser = Depends(require_permission("execution:view")),
    db: Session = Depends(get_db),
):
    job = execution_job_service.get_job(db, project_id=_project_id(current), job_id=job_id)
    if job is None:
        raise HTTPException(404, "执行任务不存在")
    return R.ok(execution_job_service.job_dict(job))


@router.post("/{job_id}/heartbeat", response_model=R[dict], summary="节点心跳（续租）")
def heartbeat(
    job_id: int,
    body: NodeRequest,
    x_ai_agent_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    _node_scope(body.node_id, x_ai_agent_token, db)
    ok = execution_job_service.heartbeat(db, job_id=job_id, node_id=body.node_id)
    if not ok:
        raise HTTPException(404, "任务不存在或不属于当前节点")
    return R.ok({"job_id": job_id, "heartbeat": True})


@router.post("/{job_id}/report", response_model=R[dict], summary="节点上报结果")
def report(
    job_id: int,
    body: ReportRequest,
    x_ai_agent_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    scope = _node_scope(body.node_id, x_ai_agent_token, db)
    job = execution_job_service.get_job(db, project_id=scope, job_id=job_id)
    if job is None:
        raise HTTPException(404, "任务不存在或不属于当前节点")
    # batch-347c / V16-017：AIQE 外部 Runner 必须先走 fenced 收口，不能被
    # execution_job_service.report 提前置为 completed，否则 complete_from_report
    # 会看到终态 Job 并拒绝回写，Node 永久停在 READY。
    if _is_aiqe_job(job):
        from app.aiqe.services.job_consumer import complete_from_report

        if body.fencing_token is None:
            raise HTTPException(
                409,
                detail={
                    "code": "FENCING_TOKEN_REQUIRED",
                    "message": "AIQE 节点上报必须携带 fencing_token（认领时的 attempt）",
                },
            )
        summary = complete_from_report(
            db,
            job_id=job.id,
            status=body.status,
            result=body.result,
            error_message=body.error_message,
            fencing_token=body.fencing_token,
            node_id=body.node_id,
        )
        if summary.get("skipped"):
            raise HTTPException(
                409,
                detail={
                    "code": summary.get("reason") or "STALE_LEASE",
                    "message": "结果被拒绝：租约/所有权已失效",
                },
            )
        db.expire_all()
        refreshed = execution_job_service.get_job(db, project_id=scope, job_id=job_id)
        if refreshed is None:
            refreshed = job
        assert refreshed is not None
        return R.ok(execution_job_service.job_dict(cast(Any, refreshed)))
    job = execution_job_service.report(
        db,
        job_id=job_id,
        node_id=body.node_id,
        status=body.status,
        summary=body.summary,
        result=body.result,
        evidence_bundle_id=body.evidence_bundle_id,
        error_message=body.error_message,
    )
    if job is None:
        raise HTTPException(404, "任务不存在或不属于当前节点")
    return R.ok(execution_job_service.job_dict(job))


@router.get("/{job_id}/payload", response_model=R[dict], summary="节点拉取可执行载荷")
def get_payload(
    job_id: int,
    node_id: str = Query(min_length=1, max_length=64),
    x_ai_agent_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    scope = _node_scope(node_id, x_ai_agent_token, db)
    job = execution_job_service.get_job(db, project_id=scope, job_id=job_id)
    if job is None:
        raise HTTPException(404, "执行任务不存在")
    payload = execution_job_service.job_payload(job)
    if _is_aiqe_job(job):
        # V16-001：外部 Runner 每次拉取载荷都由服务端重新解析策略；
        # 非 ALLOW 时立即收口 BLOCKED，绝不下发可执行载荷。
        from app.aiqe.services import execution_service

        gate = execution_service.policy_gate_for_external_runner(db, job.id)
        if gate.get("policy") is not None:
            payload = {
                **payload,
                "target_policy": gate["policy"],
                "target_policy_hash": gate["policy"].get("policy_hash"),
            }
        if not gate.get("allowed"):
            raise HTTPException(
                409,
                detail={
                    "code": gate.get("code") or "TARGET_POLICY_DENIED",
                    "decision": (gate.get("policy") or {}).get("decision"),
                    "policy_hash": (gate.get("policy") or {}).get("policy_hash"),
                    "policy": gate.get("policy"),
                },
            )
    return R.ok(
        {
            "job_id": job.id,
            "kind": job.kind,
            "attempt": job.attempt,
            "env_ref": job.env_ref,
            "timeout_seconds": job.timeout_seconds,
            "payload": payload,
        }
    )


@router.post("/{job_id}/evidence", response_model=R[dict], summary="节点上传执行证据（含 sha256 manifest）")
def upload_evidence(
    job_id: int,
    node_id: str = Query(min_length=1, max_length=64),
    fencing_token: int | None = Query(default=None, ge=1),
    files: list[UploadFile] = File(...),
    x_ai_agent_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """最小证据落盘口径；完整性门禁与篡改显红由 B4-1 加固。"""
    scope = _node_scope(node_id, x_ai_agent_token, db)
    job = execution_job_service.get_job(db, project_id=scope, job_id=job_id)
    if job is None:
        raise HTTPException(404, "执行任务不存在")
    from app.services.sports_qa_evidence import validate_upload
    from app.aiqe.services import lease
    try:
        validate_upload(db, job, node_id, fencing_token)
    except (execution_evidence_store.EvidenceStoreError, lease.StaleLeaseError,
            lease.LeaseExpired, lease.JobAlreadyTerminal) as exc:
        raise HTTPException(409, str(exc)) from exc
    payload: list[tuple[str, bytes]] = []
    for upload in files:
        payload.append((upload.filename or "", upload.file.read()))
    try:
        manifest = execution_evidence_store.save_bundle(
            job_id=job.id, attempt=job.attempt, files=payload
        )
    except execution_evidence_store.EvidenceStoreError as exc:
        raise HTTPException(400, str(exc)) from exc
    return R.ok(manifest)


@router.get("/{job_id}/evidence", response_model=R[dict], summary="执行证据清单（每次尝试一份 manifest）")
def list_evidence(
    job_id: int,
    current: CurrentUser = Depends(require_permission("execution:view")),
    db: Session = Depends(get_db),
):
    job = execution_job_service.get_job(db, project_id=_project_id(current), job_id=job_id)
    if job is None:
        raise HTTPException(404, "执行任务不存在")
    bundles = execution_evidence_store.list_bundles(job.id)
    return R.ok({"job_id": job.id, "attempt": job.attempt, "bundles": bundles})


@router.get("/{job_id}/evidence/verify", response_model=R[dict], summary="校验证据包（manifest sha256 + 完整性）")
def verify_evidence(
    job_id: int,
    attempt: int = Query(default=0, ge=0),
    current: CurrentUser = Depends(require_permission("execution:view")),
    db: Session = Depends(get_db),
):
    """B4-1：改一字节即判定 tampered，并让该证据不再满足必需证据（Design §2）。

    注意注册顺序：本路由必须在 `/{job_id}/evidence/{name}` **之前**，
    否则 `verify` 会被当成文件名走下载分支（cameltv-bug-guard：静态路径段先于路径参数）。
    """
    job = execution_job_service.get_job(db, project_id=_project_id(current), job_id=job_id)
    if job is None:
        raise HTTPException(404, "执行任务不存在")
    resolved_attempt = attempt or job.attempt
    return R.ok(
        evidence_bundle_service.verify_bundle(job.id, resolved_attempt, kind=job.kind)
    )


@router.get("/{job_id}/evidence/{name}", summary="下载执行证据文件")
def download_evidence(
    job_id: int,
    name: str,
    attempt: int = Query(default=0, ge=0),
    current: CurrentUser = Depends(require_permission("execution:view")),
    db: Session = Depends(get_db),
):
    job = execution_job_service.get_job(db, project_id=_project_id(current), job_id=job_id)
    if job is None:
        raise HTTPException(404, "执行任务不存在")
    resolved_attempt = attempt or job.attempt
    try:
        path = execution_evidence_store.resolve_file(job.id, resolved_attempt, name)
    except execution_evidence_store.EvidenceStoreError as exc:
        raise HTTPException(403, str(exc)) from exc
    return FileResponse(str(path), filename=path.name)
