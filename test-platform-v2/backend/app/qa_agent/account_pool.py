"""Generic Account Pool with exclusive per-run leasing, TTL, fencing token, and quarantine.

Prevents concurrent test runs from colliding on shared/mutually-exclusive test accounts,
reclaims expired leases safely, increments monotonic fencing tokens so stale workers cannot
write, and quarantines accounts whose logout verification fails until human inspection.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.models.qa_agent import QaAgentAccountLease
from app.services import audit_service


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _expired_unverified(row: QaAgentAccountLease) -> bool:
    until = _as_utc(row.leased_until)
    return row.status == "LEASED" and not row.last_logout_verified and (
        until is None or until <= datetime.now(UTC)
    )


def _lease_dict(row: QaAgentAccountLease) -> dict[str, Any]:
    expired = _expired_unverified(row)
    until = _as_utc(row.leased_until)
    return {
        "id": row.id,
        "project_id": row.project_id,
        "pack_slug": row.pack_slug,
        "role": row.role,
        "account_label": row.account_label,
        "secret_ref": row.secret_ref,
        "status": "QUARANTINED" if expired else row.status,
        "holder_run_id": row.holder_run_id,
        "fencing_token": row.fencing_token,
        "leased_until": until.isoformat() if until else None,
        "last_logout_verified": row.last_logout_verified,
        "quarantine_reason": "运行中断，租约到期前未核验退出" if expired else row.quarantine_reason,
    }


def register_account(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    role: str,
    account_label: str,
    secret_ref: str,
) -> dict[str, Any]:
    duplicate = db.scalar(select(QaAgentAccountLease.id).where(
        QaAgentAccountLease.project_id == int(project_id),
        QaAgentAccountLease.pack_slug == pack_slug,
        QaAgentAccountLease.secret_ref == secret_ref,
        QaAgentAccountLease.account_label != account_label,
    ))
    if duplicate is not None:
        raise APIException(code=409, msg="此账号来源已绑定其他槽位，不能重复租借", http_status=409)
    existing = db.scalar(
        select(QaAgentAccountLease).where(
            QaAgentAccountLease.project_id == int(project_id),
            QaAgentAccountLease.pack_slug == pack_slug,
            QaAgentAccountLease.account_label == account_label,
        )
    )
    if existing:
        if existing.status != "FREE":
            raise APIException(code=409, msg="账号使用中或已隔离，不能更换绑定", http_status=409)
        existing.role = role
        existing.secret_ref = secret_ref
        db.flush()
        return _lease_dict(existing)
    row = QaAgentAccountLease(
        project_id=int(project_id),
        pack_slug=pack_slug,
        role=role,
        account_label=account_label,
        secret_ref=secret_ref,
        status="FREE",
    )
    db.add(row)
    db.flush()
    return _lease_dict(row)


def list_accounts(db: Session, project_id: int, pack_slug: str | None = None) -> list[dict[str, Any]]:
    stmt = select(QaAgentAccountLease).where(QaAgentAccountLease.project_id == int(project_id))
    if pack_slug:
        stmt = stmt.where(QaAgentAccountLease.pack_slug == pack_slug)
    stmt = stmt.order_by(QaAgentAccountLease.pack_slug.asc(), QaAgentAccountLease.role.asc(), QaAgentAccountLease.account_label.asc())
    return [_lease_dict(r) for r in db.scalars(stmt)]


def acquire_lease(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    role: str,
    run_id: str,
    ttl_seconds: int = 300,
    secret_ref: str | None = None,
) -> dict[str, Any]:
    """Acquire an exclusive account lease for `(project_id, pack_slug, role)` with monotonic fencing token."""
    now = datetime.now(UTC)
    rows = list(
        db.scalars(
            select(QaAgentAccountLease)
            .where(
                QaAgentAccountLease.project_id == int(project_id),
                QaAgentAccountLease.pack_slug == pack_slug,
                QaAgentAccountLease.role == role,
            )
            .order_by(QaAgentAccountLease.id.asc())
        )
    )
    if not rows:
        raise APIException(code=409, msg=f"ACCOUNT_POOL_EMPTY: 未给 {pack_slug}/{role} 注册测试账号池槽位", http_status=409)

    if secret_ref is not None and not any(row.secret_ref == secret_ref for row in rows):
        raise APIException(code=409, msg="ACCOUNT_BINDING_MISMATCH: 账号来源与认证模板不匹配", http_status=409)
    for row in rows:
        if secret_ref is not None and row.secret_ref != secret_ref:
            continue
        if db.scalar(select(QaAgentAccountLease.id).where(
            QaAgentAccountLease.project_id == int(project_id),
            QaAgentAccountLease.pack_slug == pack_slug,
            QaAgentAccountLease.secret_ref == row.secret_ref,
            QaAgentAccountLease.id != row.id,
        )) is not None:
            raise APIException(code=409, msg="账号来源绑定不唯一，请先核对槽位", http_status=409)
        # Select is advisory. Only the conditional update grants the lease, including on SQLite.
        claimed = db.execute(
            update(QaAgentAccountLease).where(
                QaAgentAccountLease.id == row.id,
                QaAgentAccountLease.role == role,
                QaAgentAccountLease.secret_ref == row.secret_ref,
                QaAgentAccountLease.fencing_token == row.fencing_token,
                or_(QaAgentAccountLease.status == "FREE",
                    (QaAgentAccountLease.status == "LEASED") & (QaAgentAccountLease.leased_until <= now)
                    & QaAgentAccountLease.last_logout_verified.is_(True)),
            ).values(
                status="LEASED", holder_run_id=run_id,
                # Managed sessions require positive cleanup proof even if their worker dies.
                last_logout_verified=False if secret_ref is not None else row.last_logout_verified,
                fencing_token=QaAgentAccountLease.fencing_token + 1,
                leased_until=now + timedelta(seconds=max(30, int(ttl_seconds))),
            ).execution_options(synchronize_session=False)
        )
        if cast(CursorResult[Any], claimed).rowcount == 1:
            db.refresh(row)
            return _lease_dict(row)

    raise APIException(
        code=409,
        msg=f"ACCOUNT_POOL_BUSY: {pack_slug}/{role} 所有可用账号正被其他运行占用或处于隔离中",
        http_status=409,
    )


def verify_fencing_token(db: Session, *, lease_id: str, run_id: str, fencing_token: int) -> bool:
    """Reject stale workers whose lease expired or was reclaimed by a higher fencing token."""
    row = db.get(QaAgentAccountLease, lease_id, populate_existing=True)
    if row is None or row.status != "LEASED":
        return False
    leased_until = _as_utc(row.leased_until)
    if leased_until is None or leased_until <= datetime.now(UTC):
        return False
    return row.holder_run_id == run_id and int(row.fencing_token) == int(fencing_token)


def release_lease(
    db: Session,
    *,
    lease_id: str,
    run_id: str,
    fencing_token: int,
    logout_verified: bool,
    error_note: str = "",
    external_session: bool = False,
) -> dict[str, Any]:
    """Release an account lease; auto-quarantines if logout was NOT verified."""
    row = db.get(QaAgentAccountLease, lease_id, populate_existing=True)
    if row is None:
        raise APIException(code=404, msg="账号租约不存在", http_status=404)
    if row.status != "LEASED" or row.holder_run_id != run_id or int(row.fencing_token) != int(fencing_token):
        raise APIException(code=409, msg="STALE_FENCING_TOKEN: 租约已过期或已被新运行接管", http_status=409)
    until = _as_utc(row.leased_until)
    clean = bool(until and until > datetime.now(UTC) and (logout_verified or external_session))
    released = db.execute(
        update(QaAgentAccountLease).where(
            QaAgentAccountLease.id == lease_id, QaAgentAccountLease.holder_run_id == run_id,
            QaAgentAccountLease.fencing_token == fencing_token, QaAgentAccountLease.status == "LEASED",
        ).values(
            last_logout_verified=bool(clean and logout_verified), holder_run_id=None, leased_until=None,
            status="FREE" if clean else "QUARANTINED",
            quarantine_reason="" if clean else (error_note or "租约过期或退出校验未通过，已隔离"),
        ).execution_options(synchronize_session=False)
    )
    if cast(CursorResult[Any], released).rowcount != 1:
        raise APIException(code=409, msg="STALE_FENCING_TOKEN: 该租约已失效", http_status=409)
    db.refresh(row)
    return _lease_dict(row)


def unlock_account(
    db: Session,
    *,
    project_id: int,
    lease_id: str,
    user_id: int,
    note: str,
) -> dict[str, Any]:
    """Human operator releases a quarantined account after confirming session cleanup."""
    row = db.get(QaAgentAccountLease, lease_id)
    if row is None or row.project_id != int(project_id):
        raise APIException(code=404, msg="账号槽位不存在", http_status=404)
    if row.status != "QUARANTINED" and not _expired_unverified(row):
        raise APIException(code=409, msg="只能解除已隔离的账号", http_status=409)
    if len((note or "").strip()) < 4:
        raise APIException(code=422, msg="请填写简短核对说明后再解除隔离", http_status=422)
    result = db.execute(update(QaAgentAccountLease).where(
        QaAgentAccountLease.id == row.id, QaAgentAccountLease.project_id == int(project_id),
        QaAgentAccountLease.fencing_token == row.fencing_token, QaAgentAccountLease.status == row.status,
    ).values(status="FREE", holder_run_id=None, leased_until=None, last_logout_verified=True,
             quarantine_reason="").execution_options(synchronize_session=False))
    if cast(CursorResult[Any], result).rowcount != 1:
        raise APIException(code=409, msg="账号状态已改变，请刷新后核对", http_status=409)
    db.refresh(row)
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.account_unlocked", target=lease_id, detail=note[:200])
    return _lease_dict(row)
