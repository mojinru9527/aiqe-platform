"""Cross-Version Defect Ledger Auto-Retest & 3-Column Version Quality Ledger (100% project-agnostic).

1. Pulls all `OPEN` / `FIXED_PENDING_VERIFY` historical defects from `qa_defect_ledger` into
   a dedicated retest queue when starting a new release version.
2. After execution, reconciles current findings & passed retest fingerprints against the ledger,
   persists status updates, and emits a sealed 3-column Version Quality Ledger:
   - `verified_fixed` (`✅ 本轮已验证修复（VERIFIED_FIXED）`)
   - `still_reproducible` (`⚠️ 历史遗留仍可复现（STILL_REPRODUCIBLE）`)
   - `new_defects` (`🆕 本轮新发现缺陷（NEW_DEFECT）`)
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.qa_governance import QaDefectLedger
from app.qa_agent.eval_revision import EvalCaseItem
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.repro_pack import compute_defect_fingerprint


class LedgerDefectItem(BaseModel):
    fingerprint: str
    severity: str = "P1"
    status: str = "OPEN"
    title: str
    root_cause: str = ""
    fix_suggestion: str = ""
    first_version_id: str | None = None
    last_version_id: str | None = None
    business_retest: dict[str, str] | None = None


class VersionQualityLedger(BaseModel):
    pack_slug: str
    version_id: str
    verified_fixed: list[LedgerDefectItem] = Field(default_factory=list)
    still_reproducible: list[LedgerDefectItem] = Field(default_factory=list)
    new_defects: list[LedgerDefectItem] = Field(default_factory=list)
    markdown_report: str = ""
    ledger_proof: str = ""


def _to_item(row: QaDefectLedger) -> LedgerDefectItem:
    return LedgerDefectItem(
        fingerprint=row.fingerprint,
        severity=row.severity,
        status=row.status,
        title=row.title,
        root_cause=row.root_cause,
        fix_suggestion=row.fix_suggestion,
        first_version_id=row.first_version_id,
        last_version_id=row.last_version_id,
        business_retest={
            k: str(row.repro_pack_json[k]) for k in (
                "rule_key", "subject", "check_id", "revision", "run_id", "verified_run", "changed_rule_run", "change_reviewer", "change_note"
            ) if row.repro_pack_json.get(k)
        } if row.business_finding else None,
    )


def list_defect_ledger(
    db: Session,
    *,
    project_id: int,
    pack_slug: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    stmt = select(QaDefectLedger).where(QaDefectLedger.project_id == int(project_id))
    if pack_slug:
        stmt = stmt.where(QaDefectLedger.pack_slug == pack_slug)
    if status:
        stmt = stmt.where(QaDefectLedger.status == status)
    rows = list(db.execute(stmt.order_by(QaDefectLedger.updated_at.desc()).limit(max(1, min(limit, 500)))).scalars().all())
    return {
        "total": len(rows),
        "items": [_to_item(r).model_dump(mode="json") for r in rows],
    }


def build_historical_retest_queue(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
) -> list[EvalCaseItem]:
    """Pull all OPEN & FIXED_PENDING_VERIFY defects from prior versions into a retest queue."""
    rows = list(
        db.execute(
            select(QaDefectLedger)
            .where(
                QaDefectLedger.project_id == int(project_id),
                QaDefectLedger.pack_slug == pack_slug,
                QaDefectLedger.status.in_(("OPEN", "FIXED_PENDING_VERIFY")),
            )
            .order_by(QaDefectLedger.severity.asc(), QaDefectLedger.created_at.asc())
        )
        .scalars()
        .all()
    )
    queue: list[EvalCaseItem] = []
    for idx, row in enumerate(rows, start=1):
        prio = row.severity if row.severity in ("P0", "P1", "P2") else "P1"
        queue.append(
            EvalCaseItem(
                case_id=f"RETEST-{idx:02d}-{row.fingerprint[:8]}",
                dimension="functional",
                priority=prio,  # type: ignore[arg-type]
                title=f"历史缺陷复测：{row.title}",
                preconditions=f"历史缺陷指纹 {row.fingerprint[:12]}（原状态={row.status}）",
                steps=[
                    f"按历史复现包重放触发路径（fingerprint={row.fingerprint[:12]}）",
                    f"核验历史根因是否已彻底消除：{row.root_cause[:120] or row.title}",
                ],
                oracle={
                    "historical_defect_fingerprint": row.fingerprint,
                    "must_not_reproduce": True,
                },
                requirement_ref="",
                status="NOT_RUN",
                diff_status="ADDED",
                blocks_release=prio in ("P0", "P1"),
            )
        )
    return queue


def reconcile_version_defect_ledger(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    version_id: str,
    current_findings: Sequence[dict[str, Any]],
    verified_passed_fingerprints: Sequence[str] = (),
) -> VersionQualityLedger:
    """Reconcile a version's findings against `qa_defect_ledger` into a 3-column quality ledger."""
    now = datetime.now(UTC)
    existing_rows = list(
        db.execute(
            select(QaDefectLedger).where(
                QaDefectLedger.project_id == int(project_id),
                QaDefectLedger.pack_slug == pack_slug,
            )
        )
        .scalars()
        .all()
    )
    by_fp: dict[str, QaDefectLedger] = {r.fingerprint.lower(): r for r in existing_rows}

    passed_set = {fp.strip().lower() for fp in verified_passed_fingerprints if str(fp).strip()}
    active_finding_fps: set[str] = set()

    verified_fixed: list[LedgerDefectItem] = []
    still_reproducible: list[LedgerDefectItem] = []
    new_defects: list[LedgerDefectItem] = []

    # 1. Process current findings -> classify as STILL_REPRODUCIBLE vs NEW_DEFECT
    for raw in current_findings:
        if not isinstance(raw, dict):
            continue
        fp = str(raw.get("fingerprint") or "").strip().lower()
        if not fp:
            fp = compute_defect_fingerprint(
                pack_slug=pack_slug,
                target_ref=str(raw.get("target_ref") or raw.get("case_id") or ""),
                reason=str(raw.get("reason") or raw.get("title") or ""),
            )
        active_finding_fps.add(fp)
        title = str(raw.get("title") or raw.get("summary") or raw.get("reason") or "Unnamed defect")[:300]
        severity = str(raw.get("severity") or "P1")
        root_cause = str(raw.get("root_cause") or raw.get("root_cause_summary") or "")
        fix_suggestion = str(raw.get("fix_suggestion") or "")
        repro_pack = raw.get("repro_pack") if isinstance(raw.get("repro_pack"), dict) else {}

        existing = by_fp.get(fp)
        if existing is not None and existing.business_finding:
            # Client-supplied findings cannot replace server-produced evidence.
            if existing.status in ("OPEN", "FIXED_PENDING_VERIFY"):
                still_reproducible.append(_to_item(existing))
            continue
        if existing is not None and existing.status in ("OPEN", "FIXED_PENDING_VERIFY", "VERIFIED_FIXED"):
            existing.status = "OPEN"
            existing.last_version_id = version_id
            if root_cause:
                existing.root_cause = root_cause
            if fix_suggestion:
                existing.fix_suggestion = fix_suggestion
            if repro_pack:
                existing.repro_pack_json = repro_pack
            existing.updated_at = now
            still_reproducible.append(_to_item(existing))
        else:
            row = QaDefectLedger(
                project_id=int(project_id),
                pack_slug=pack_slug,
                fingerprint=fp,
                first_version_id=version_id,
                last_version_id=version_id,
                severity=severity,
                status="OPEN",
                title=title,
                root_cause=root_cause,
                fix_suggestion=fix_suggestion,
                repro_pack_json=repro_pack,
            )
            db.add(row)
            by_fp[fp] = row
            new_defects.append(_to_item(row))

    # 2. Historical OPEN / FIXED_PENDING_VERIFY defects explicitly re-verified PASS -> VERIFIED_FIXED
    for fp, row in by_fp.items():
        if fp in active_finding_fps or row.business_finding:
            continue
        if row.status in ("OPEN", "FIXED_PENDING_VERIFY") and fp in passed_set:
            row.status = "VERIFIED_FIXED"
            row.last_version_id = version_id
            row.updated_at = now
            verified_fixed.append(_to_item(row))

    db.flush()

    md_lines = [
        f"## 跨版本缺陷质量台账（`{pack_slug}` · `{version_id}`）",
        "",
        f"### ✅ 本轮已验证修复（VERIFIED_FIXED · {len(verified_fixed)}）",
        *(
            [f"- `[{d.severity}]` **{d.title}** (`{d.fingerprint[:10]}`)" for d in verified_fixed]
            or ["- 无"]
        ),
        "",
        f"### ⚠️ 历史遗留仍可复现（STILL_REPRODUCIBLE · {len(still_reproducible)}）",
        *(
            [
                f"- `[{d.severity}]` **{d.title}** (`{d.fingerprint[:10]}`) — 根因：{d.root_cause or '待补充'}"
                for d in still_reproducible
            ]
            or ["- 无"]
        ),
        "",
        f"### 🆕 本轮新发现缺陷（NEW_DEFECT · {len(new_defects)}）",
        *(
            [
                f"- `[{d.severity}]` **{d.title}** (`{d.fingerprint[:10]}`) — 建议：{d.fix_suggestion or '待补充'}"
                for d in new_defects
            ]
            or ["- 无"]
        ),
    ]

    ledger = VersionQualityLedger(
        pack_slug=pack_slug,
        version_id=version_id,
        verified_fixed=verified_fixed,
        still_reproducible=still_reproducible,
        new_defects=new_defects,
        markdown_report="\n".join(md_lines),
    )
    proof = stable_digest(ledger.model_dump(mode="json", exclude={"ledger_proof"}))
    return ledger.model_copy(update={"ledger_proof": proof})
