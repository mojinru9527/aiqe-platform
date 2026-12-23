"""v1.4 FIX-006：Reconciler 状态收敛测试。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.aiqe.models.run import NodeRun, StepAttempt, TestRun
from app.aiqe.services.reconciler import reconcile
from app.models.execution_job import ExecutionJob


def _seed(db, *, job_status="running", lease_delta=-3600, node_status="RUNNING"):
    run = TestRun(
        project_id=1, run_key=f"RUN-REC-{job_status}-{node_status}", source_type="manual", status="RUNNING"
    )
    db.add(run)
    db.flush()
    node = NodeRun(
        run_id=run.id, node_key="n1", driver_key="http", status=node_status, attempt_count=1
    )
    db.add(node)
    db.flush()
    attempt = StepAttempt(
        node_run_id=node.id, step_key="n1", attempt_no=1, status="RUNNING"
    )
    db.add(attempt)
    job = ExecutionJob(
        project_id=1,
        kind="api",
        status=job_status,
        payload_json=f'{{"run_id":"{run.id}","node_run_id":"{node.id}"}}',
        claimed_at=datetime.now(UTC) - timedelta(hours=2),
        started_at=datetime.now(UTC) - timedelta(hours=2),
        heartbeat_at=datetime.now(UTC) - timedelta(hours=2),
        lease_expires_at=datetime.now(UTC) + timedelta(seconds=lease_delta),
        created_at=datetime.now(UTC) - timedelta(hours=2),
    )
    db.add(job)
    db.flush()
    node.execution_job_id = job.id
    db.commit()
    return run, node, job, attempt


def test_expired_lease_requeues_node_and_expires_job(db_session):
    # AUD-006：租约过期先重排（未超过 requeue_limit），不是直接 ERROR。
    run, node, job, _ = _seed(db_session)
    stats = reconcile(db_session, stale_seconds=60)
    db_session.commit()
    db_session.expire_all()
    assert stats["nodes_closed"] == 1
    assert job.id in stats["expired_jobs"]
    node = db_session.get(NodeRun, node.id)
    assert node.status == "PENDING"
    assert node.error_class == ""
    run = db_session.get(TestRun, run.id)
    assert run.status == "RUNNING"
    job = db_session.get(ExecutionJob, job.id)
    assert job.status == "expired"
    assert job.error_message == "LEASE_EXPIRED"


def test_expired_lease_does_not_requeue_when_fencing_fails(db_session, monkeypatch):
    from app.aiqe.services import lease

    _, node, job, _ = _seed(db_session)

    def unavailable(*args, **kwargs):
        raise LookupError("missing fencing state")

    monkeypatch.setattr(lease, "bump_fencing_token", unavailable)
    with pytest.raises(LookupError):
        reconcile(db_session, stale_seconds=60)
    assert node.status == "RUNNING"
    db_session.rollback()
    assert node.execution_job_id == job.id
    assert job.status == "running"


def test_sports_serial_successor_is_not_a_missing_job(db_session):
    run, _, _, _ = _seed(db_session, lease_delta=3600)
    run.source_type = "sports_qa"
    successor = NodeRun(run_id=run.id, node_key="later", driver_key="playwright", status="PENDING")
    db_session.add(successor)
    db_session.commit()
    reconcile(db_session, stale_seconds=60)
    db_session.refresh(successor)
    assert successor.status == "PENDING"
    assert not successor.error_class


def test_failed_job_closes_node(db_session):
    run, node, job, _ = _seed(db_session, job_status="failed", lease_delta=3600)
    job.error_message = "runner crashed"
    db_session.commit()
    reconcile(db_session, stale_seconds=60)
    db_session.commit()
    db_session.expire_all()
    node = db_session.get(NodeRun, node.id)
    assert node.status == "FAILED"
    assert node.error_class == "JOB_FAILED"
    assert db_session.get(TestRun, run.id).outcome == "FAIL"


def test_stale_pending_job_blocks_node(db_session):
    run, node, _, _ = _seed(
        db_session, job_status="pending", lease_delta=3600, node_status="READY"
    )
    reconcile(db_session, stale_seconds=60)
    db_session.commit()
    db_session.expire_all()
    node = db_session.get(NodeRun, node.id)
    assert node.status == "BLOCKED"
    assert node.error_class == "NODE_UNAVAILABLE"
    run = db_session.get(TestRun, run.id)
    assert run.status == "COMPLETED" and run.outcome == "INCOMPLETE"


def test_all_nodes_terminal_finalizes_run(db_session):
    run, node, _, attempt = _seed(db_session, job_status="success", lease_delta=3600)
    node.status = "PASSED"
    attempt.status = "PASSED"
    db_session.commit()
    reconcile(db_session, stale_seconds=60)
    db_session.commit()
    db_session.expire_all()
    run = db_session.get(TestRun, run.id)
    assert run.status == "COMPLETED" and run.outcome == "PASS"


def test_completed_without_outcome_is_error(db_session):
    run = TestRun(project_id=1, run_key="RUN-REC-BAD", source_type="manual", status="COMPLETED")
    db_session.add(run)
    db_session.commit()
    reconcile(db_session)
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(TestRun, run.id).status == "ERROR"


def test_running_without_nodes_is_error(db_session):
    run = TestRun(project_id=1, run_key="RUN-REC-ORPHAN", source_type="manual", status="RUNNING")
    db_session.add(run)
    db_session.commit()
    reconcile(db_session)
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(TestRun, run.id).status == "ERROR"
