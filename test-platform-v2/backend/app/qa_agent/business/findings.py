"""Record only reproducible rule violations. A probe or missing field never files a defect."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.qa_governance import QaDefectLedger
from app.qa_agent import governance_store
from app.qa_agent.business.evaluate import assertion_title
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.pack_loader import stable_digest


def _obligation(rule: dict, check: dict) -> str:
    # Widening a time limit or changing a join cannot demonstrate that the product was fixed.
    # Line-level result IDs append "-<line key>". Definition names cannot contain a hyphen.
    definition_id = check["id"].partition("-")[0]
    spec: dict = next((c for c in rule["checks"] if c["id"] == definition_id), {})
    return stable_digest(
        {
            "identity": [rule.get(k) for k in ("identity", "applies", "lines", "line_key")],
            "sources": rule["sources"],
            "check": {k: v for k, v in spec.items() if k != "label"},
        }
    )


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
        obligation = _obligation(rule, check)
        old = db.scalar(
            select(QaDefectLedger).filter_by(project_id=scope.project_id, pack_slug=scope.pack_slug, fingerprint=key)
        )
        if check["status"] == "PASS":
            if old and old.status in ("OPEN", "STILL_REPRODUCIBLE", "NEW_DEFECT", "FIXED_PENDING_VERIFY"):
                if old.repro_pack_json.get("obligation") != obligation:
                    old.status = "FIXED_PENDING_VERIFY"
                    old.repro_pack_json = {
                        **old.repro_pack_json,
                        "changed_rule_run": run_id,
                        "changed_rule_revision": plan["revision"],
                    }
                    continue
                old.status = "VERIFIED_FIXED"
                old.repro_pack_json = {
                    **old.repro_pack_json,
                    "verified_run": run_id,
                    "verified_revision": plan["revision"],
                }
            continue
        label = assertion_title(check)
        reason = f"{label} · 应为 {check.get('expected')}，实测 {check.get('actual')}"[:500]
        title = f"{rule['title']} · {plan['subject']} · {label}"[:260]
        proof = {
            "run_id": run_id,
            "obligation": obligation,
            "sub_goal_id": goal.sub_goal_id,
            "revision": plan["revision"],
            "artifact_id": result["artifact_id"],
            "check_id": check["id"],
            "reason": reason,
            "rule_key": rule["rule_key"],
            "subject": plan["subject"],
            "evidence_digest": result["evidence_digest"],
        }
        if old and old.business_finding and old.status not in ("VERIFIED_FIXED", "WAIVED"):
            original = old.repro_pack_json
            proof["first_failure"] = original.get("first_failure") or {
                k: original.get(k) for k in ("run_id", "obligation", "artifact_id", "revision", "reason")
            }
            proof["obligation"] = original.get("obligation")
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
            measured_business=True,
        )
        items.append({"fingerprint": key, "title": title, "severity": "P1", **proof})
    return items


def accept_change(db: Session, scope: KnowledgeScope, fingerprint: str, *, run_id: str, note: str, actor: str) -> dict:
    """Archive a superseded expectation only after reviewing a fresh run under its replacement."""
    from app.aiqe.services.evidence_redactor import redact_text
    from app.qa_agent.business.contracts import FrozenPlan
    from app.qa_agent.business.learning import run_for_scope
    from app.qa_agent.business.readiness import _proof
    from app.qa_agent.business.registry import invalid, resolve, verify_plan
    from app.services.audit_service import write_audit

    row = db.scalar(
        select(QaDefectLedger)
        .filter_by(
            project_id=scope.project_id,
            pack_slug=scope.pack_slug,
            last_version_id=scope.version_id,
            fingerprint=fingerprint,
            status="FIXED_PENDING_VERIFY",
        )
        .with_for_update()
    )
    if not row or not row.business_finding or row.repro_pack_json.get("changed_rule_run") != run_id:
        invalid("该反例没有可复核的新规则证据，或复测结果已更新")
    current = row.repro_pack_json
    run = run_for_scope(db, scope, run_id)
    body = run.session_json or {}
    match = False
    for goal in body.get("sub_goals") or []:
        if not goal.get("business_plan"):
            continue
        plan = FrozenPlan.model_validate(goal["business_plan"])
        if (
            plan.origin != "reviewed"
            or plan.revision != current["changed_rule_revision"]
            or plan.definition.rule_key != current["rule_key"]
            or plan.subject != current["subject"]
        ):
            continue
        verify_plan(db, scope, resolve(db, scope), plan)
        if _proof(db, scope, run, plan):
            match = True
            break
    if not match or (body.get("report") or {}).get("release_verdict") != "GO":
        invalid("需要当前规则、同一对象和完整通过的复测证据")
    note = redact_text(note).strip()[:500]
    if len(note) < 5:
        invalid("请说明原要求被替代的具体依据", 422)
    row.status = "WAIVED"
    row.repro_pack_json = {**current, "change_reviewer": actor, "change_note": note}
    write_audit(
        db,
        project_id=scope.project_id,
        username=actor,
        action="qa.business.review_change",
        target=fingerprint,
        detail=f"{run_id} · {note}",
    )
    db.flush()
    return {"status": row.status, "fingerprint": fingerprint, "run_id": run_id}
