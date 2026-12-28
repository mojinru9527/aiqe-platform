"""Record only reproducible rule violations. A probe or missing field never files a defect."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.qa_governance import QaDefectLedger
from app.qa_agent import governance_store
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.pack_loader import stable_digest


def reconcile(db: Session, scope: KnowledgeScope, run_id: str, goal, result: dict) -> list[dict]:
    plan = goal.business_plan or {}
    rule = plan.get("definition") or {}
    if not plan.get("revision") or plan.get("revision") != result.get("revision"):
        return []
    items = []
    for check in result.get("checks") or []:
        if check["status"] not in ("PASS", "FAIL") or not check.get("evidence"):
            continue
        # Business identity survives an alias or threshold revision. A different
        # object, release or assertion must never close the previous failure.
        key = stable_digest(
            [
                "business",
                scope.project_id,
                scope.pack_slug,
                scope.version_id,
                scope.environment,
                rule["rule_key"],
                plan["subject"],
                check["id"],
            ]
        )
        if check["status"] == "PASS":
            old = db.scalar(
                select(QaDefectLedger).filter_by(
                    project_id=scope.project_id, pack_slug=scope.pack_slug, fingerprint=key
                )
            )
            if old and old.status in ("OPEN", "STILL_REPRODUCIBLE", "NEW_DEFECT", "FIXED_PENDING_VERIFY"):
                old.status = "VERIFIED_FIXED"
                old.repro_pack_json = {
                    **old.repro_pack_json,
                    "verified_run": run_id,
                    "verified_revision": plan["revision"],
                }
            continue
        reason = f"{check['label']} · 应为 {check.get('expected')}，实测 {check.get('actual')}"[:500]
        title = f"{rule['title']} · {plan['subject']} · {check['label']}"[:260]
        proof = {
            "run_id": run_id,
            "sub_goal_id": goal.sub_goal_id,
            "revision": plan["revision"],
            "artifact_id": result["artifact_id"],
            "check_id": check["id"],
            "reason": reason,
            "rule_key": rule["rule_key"],
            "subject": plan["subject"],
            "evidence_digest": result["evidence_digest"],
        }
        governance_store.upsert_defect_ledger_entry(
            db,
            project_id=scope.project_id,
            pack_slug=scope.pack_slug,
            version_id=scope.version_id,
            fingerprint=key,
            title=title,
            severity="P1",
            root_cause="业务断言不符，具体原因待排查",
            fix_suggestion="核对关联键、原始事件及生效规则，修复后同对象复测",
            repro_pack=proof,
        )
        items.append({"fingerprint": key, "title": title, "severity": "P1", **proof})
    return items
