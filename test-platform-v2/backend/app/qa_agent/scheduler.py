"""Native Declarative Scheduler for Project Pack suites (L0 auto / L1 template / L2 confirmed)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.models.qa_agent import QaAgentRun, QaAgentSchedule
from app.qa_agent.notifier import notify_run_result
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.risk_policy import evaluate_autonomy
from app.qa_agent.verification.history import recurring_matrix_key
from app.services import audit_service


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _schedule_dict(row: QaAgentSchedule) -> dict[str, Any]:
    last = _as_utc(row.last_run_at)
    upcoming = _as_utc(row.next_run_at)
    created = _as_utc(row.created_at)
    return {
        "id": row.id,
        "project_id": row.project_id,
        "pack_slug": row.pack_slug,
        "suite_id": row.suite_id,
        "name": row.name,
        "environment": row.environment,
        "interval_minutes": row.interval_minutes,
        "enabled": row.enabled,
        "risk_level": row.risk_level,
        "approved_template_hash": row.approved_template_hash,
        "max_runs": row.max_runs,
        "total_runs": row.total_runs,
        "last_run_id": row.last_run_id,
        "last_run_at": last.isoformat() if last else None,
        "next_run_at": upcoming.isoformat() if upcoming else None,
        "created_at": created.isoformat() if created else None,
    }


def list_schedules(db: Session, project_id: int, pack_slug: str | None = None) -> list[dict[str, Any]]:
    stmt = select(QaAgentSchedule).where(QaAgentSchedule.project_id == int(project_id))
    if pack_slug:
        stmt = stmt.where(QaAgentSchedule.pack_slug == pack_slug)
    stmt = stmt.order_by(QaAgentSchedule.created_at.desc())
    return [_schedule_dict(r) for r in db.scalars(stmt)]


def create_schedule(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    pack_slug: str,
    suite_id: str,
    name: str,
    environment: str = "test",
    interval_minutes: int = 60,
    max_runs: int = 0,
    human_confirmed: bool = False,
    template_hash: str | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    from app.qa_agent import service as qa_service

    pack, _ = qa_service._load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    suite = pack.suites.get(suite_id)
    if suite is None:
        raise APIException(code=404, msg=f"套件 {suite_id} 不存在", http_status=404)

    decision = evaluate_autonomy(pack, suite, environment=environment, human_confirmed=human_confirmed)
    if {"local-mock-only", "requires-event"}.intersection(suite.tags):
        raise APIException(code=422, msg="本地模拟或需要事件标识的套件无法直接定时巡检", http_status=422)
    if (template_hash is not None or (human_confirmed and decision.risk_level != "L0")) and template_hash != decision.template_hash:
        raise APIException(code=409, msg="TEMPLATE_CHANGED: 请核对巡检套件、环境和回滚配置后重新确认", http_status=409)
    if not decision.allowed:
        raise APIException(code=422, msg=f"定时任务未通过分级自治策略：{decision.reason}", http_status=422)

    now = datetime.now(UTC)
    interval = max(5, min(int(interval_minutes), 10080))
    row = QaAgentSchedule(
        project_id=int(project_id),
        pack_slug=pack.slug,
        suite_id=suite.suite_id,
        name=(name or f"定时巡检：{suite.name}")[:190],
        environment=environment,
        interval_minutes=interval,
        enabled=True,
        risk_level=decision.risk_level,
        approved_template_hash=decision.template_hash,
        approved_by=user_id if decision.risk_level != "L0" else None,
        max_runs=max(0, int(max_runs)),
        total_runs=0,
        next_run_at=now + timedelta(minutes=interval),
        created_by=user_id,
    )
    db.add(row)
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.schedule_created", target=row.id, detail=f"{pack_slug}/{suite_id}")
    return _schedule_dict(row)


def toggle_schedule(db: Session, *, project_id: int, schedule_id: str, enabled: bool) -> dict[str, Any]:
    row = db.get(QaAgentSchedule, schedule_id)
    if row is None or row.project_id != int(project_id):
        raise APIException(code=404, msg="定时任务不存在", http_status=404)
    row.enabled = bool(enabled)
    if row.enabled:
        row.next_run_at = datetime.now(UTC) + timedelta(minutes=row.interval_minutes)
    db.flush()
    return _schedule_dict(row)


def trigger_schedule(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    schedule_id: str,
    runner: Any = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    from app.qa_agent import service as qa_service

    row = db.get(QaAgentSchedule, schedule_id)
    if row is None or row.project_id != int(project_id):
        raise APIException(code=404, msg="定时任务不存在", http_status=404)
    if row.max_runs > 0 and row.total_runs >= row.max_runs:
        row.enabled = False
        db.flush()
        raise APIException(code=409, msg="SCHEDULE_BUDGET_EXHAUSTED: 已达到最大定时轮数上限并自动暂停", http_status=409)

    pack, _ = qa_service._load_effective_pack(db, project_id, row.pack_slug, packs_root=packs_root)
    suite = pack.suites.get(row.suite_id)
    if not suite:
        raise APIException(code=404, msg="定时套件已不存在", http_status=404)
    decision = evaluate_autonomy(pack, suite, environment=row.environment)
    if (decision.risk_level != "L0" or row.approved_by is not None) and (
        not row.approved_by or row.approved_template_hash != decision.template_hash
    ):
        raise APIException(code=409, msg="定时套件内容或环境已改变，需要重新审批", http_status=409)
    run_dict = qa_service.launch_suite_run(
        db,
        project_id=project_id,
        user_id=user_id,
        pack_slug=row.pack_slug,
        suite_id=row.suite_id,
        environment=row.environment,
        human_confirmed=bool(row.approved_by is not None),
        expected_template_hash=decision.template_hash,
        mode="schedule",
        runner=runner,
        packs_root=packs_root,
    )
    now = datetime.now(UTC)
    previous_id = row.last_run_id
    row.last_run_id = run_dict["id"]
    row.last_run_at = now
    row.total_runs += 1
    row.next_run_at = now + timedelta(minutes=row.interval_minutes)
    if row.max_runs > 0 and row.total_runs >= row.max_runs:
        row.enabled = False
    db.flush()

    # Fire configured Webhook / Feishu / DingTalk notification (non-blocking)
    notify_res: dict[str, Any] = {"sent": False, "skipped": True}
    try:
        pack, pack_row = qa_service._load_effective_pack(db, project_id, row.pack_slug, packs_root=packs_root)
        notif_cfg = (pack_row.config_override_json or {}).get("notifications") if pack_row else None
        # Only coalesce identical, previously delivered matrix alerts for this exact schedule.
        pattern = recurring_matrix_key(run_dict)
        fingerprint = stable_digest([row.id, pattern, notif_cfg]) if pattern and notif_cfg else ""
        last = db.get(QaAgentRun, previous_id) if previous_id and fingerprint else None
        repeated = (last is not None and last.project_id == row.project_id
                    and (last.summary_json or {}).get("_delivered_alert") == fingerprint)
        if repeated and all(i["state"] == "ongoing" for i in run_dict["summary"]["issue_history"]):
            notify_res = {"sent": False, "skipped": True, "reason": "与上次已送达的站点异常相同"}
        else:
            notify_res = notify_run_result(notif_cfg, pack_name=pack.display_name, run=run_dict)
            repeated = False
        if fingerprint and (repeated or notify_res.get("sent")):
            saved = db.get(QaAgentRun, run_dict["id"])
            if saved:
                saved.summary_json = {**(saved.summary_json or {}), "_delivered_alert": fingerprint}
                db.flush()
    except Exception as exc:
        notify_res = {"sent": False, "skipped": False, "error": type(exc).__name__}
    return {"schedule": _schedule_dict(row), "run": run_dict, "notification": notify_res}


def tick_due_schedules(
    db: Session,
    *,
    project_id: int | None = None,
    runner: Any = None,
    packs_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Run all due enabled schedules (callable from background scheduler or CLI/API)."""
    now = datetime.now(UTC)
    stmt = select(QaAgentSchedule).where(QaAgentSchedule.enabled.is_(True))
    if project_id is not None:
        stmt = stmt.where(QaAgentSchedule.project_id == int(project_id))
    triggered: list[dict[str, Any]] = []
    for row in db.scalars(stmt):
        due_at = _as_utc(row.next_run_at)
        if due_at is not None and due_at > now:
            continue
        if row.max_runs > 0 and row.total_runs >= row.max_runs:
            row.enabled = False
            continue
        triggered.append(
            trigger_schedule(
                db,
                project_id=row.project_id,
                user_id=row.created_by,
                schedule_id=row.id,
                runner=runner,
                packs_root=packs_root,
            )
        )
    db.flush()
    return triggered


def tick_due_schedules_in_new_session() -> int:
    """APScheduler background callback: opens an isolated DB session and ticks due schedules."""
    from app.core.db import SessionLocal

    db = SessionLocal()
    try:
        results = tick_due_schedules(db)
        db.commit()
        return len(results)
    except Exception:
        db.rollback()
        return 0
    finally:
        db.close()
