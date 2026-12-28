"""Evidence checks at signoff, including after a rule or contract change."""

from __future__ import annotations

import json
from collections import defaultdict

from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.qa_agent.business.contracts import FrozenPlan
from app.qa_agent.business.evaluate import evaluate
from app.qa_agent.business.observations import replay_reader
from app.qa_agent.business.registry import resolve, scoped, verify_plan
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.pack_loader import stable_digest


def _block(msg: str) -> dict:
    return {"code": "BUSINESS_PROOF_REQUIRED", "severity": "BLOCKER", "message": msg}


def _proof(db: Session, scope: KnowledgeScope, run, plan: FrozenPlan) -> bool:
    from app.qa_agent.engine.runtime import agent_runtime

    if not run or run.pack_slug != scope.pack_slug or run.environment != scope.environment:
        return False
    js = run.session_json or {}
    report = js.get("report") or {}
    if report.get("report_proof") != stable_digest({k: v for k, v in report.items() if k != "report_proof"}):
        return False
    for part in report.get("sub_goal_results", []):
        proof = (part.get("evidence") or {}).get("business_result") or {}
        if part["outcome"] != "PASS" or proof.get("plan_digest") != plan.digest():
            continue
        path, _ = agent_runtime.get_run_artifact_file(
            db, project_id=scope.project_id, run_id=run.session_id, artifact_id=proof["artifact_id"]
        )
        observed = json.loads(path.read_text(encoding="utf8"))
        result = evaluate(plan, replay_reader(observed))
        if (
            result["outcome"] == "PASS"
            and result["checks"] == proof["checks"]
            and stable_digest(observed) == proof["evidence_digest"]
        ):
            return True
    return False


def gates(db: Session, version, cases, sessions: list) -> list[dict]:
    scope = KnowledgeScope(version.project_id, version.pack_slug, version.id)
    approved = {r.id: r for r in db.scalars(scoped(scope).filter_by(status="approved"))}
    by_id = {run.session_id: run for run in sessions}
    plans = [c for c in cases if c.oracle.get("verifiability") == "business_check"]
    if not plans and not approved:
        return []
    issues = []
    covered = set()
    for case in plans:
        try:
            plan = FrozenPlan.model_validate(case.oracle["business_plan"])
            verify_plan(db, scope, resolve(db, scope), plan)
            latest = (case.execution_history or [{}])[-1]
            run = by_id.get(latest.get("session_id"))
            if case.status != "PASS" or not _proof(db, scope, run, plan):
                issues.append(_block(f"{case.case_id} 缺少可重算的业务通过证据"))
            elif plan.revision:
                covered.add(plan.revision)
        except (APIException, ValueError, KeyError, OSError, TypeError):
            issues.append(_block(f"{case.case_id} 规则或实测证据已失效，请重新生成并验证"))
    # Publishing a new version-scoped obligation invalidates even an earlier
    # all-green plan. A successful targeted run may cover it if it is not already
    # represented by a case. A stale case still has its own blocking gate.
    for revision in approved.keys() - covered:
        ok = False
        for run in sorted(sessions, key=lambda s: s.updated_at, reverse=True):
            js = run.session_json or {}
            binding = (js.get("planning_provenance") or {}).get("business_binding") or {}
            if binding.get("revision") != revision or (js.get("report") or {}).get("release_verdict") != "GO":
                continue
            try:
                goals = js.get("sub_goals") or []
                if len(goals) == 1:
                    plan = FrozenPlan.model_validate(goals[0]["business_plan"])
                    verify_plan(db, scope, resolve(db, scope), plan)
                    ok = plan.revision == revision and _proof(db, scope, run, plan)
            except (APIException, ValueError, KeyError, OSError, TypeError):
                ok = False
            break
        if not ok:
            issues.append(_block(f"尚未通过当前业务规则实测 · {approved[revision].title}"))
    return issues


def unresolved_failures(sessions: list) -> bool:
    """A successful repeat may close only a failure of the same object and business checks."""
    verified: defaultdict[tuple, set[str]] = defaultdict(set)
    for row in sorted(sessions, key=lambda s: s.updated_at, reverse=True):
        report = (row.session_json or {}).get("report") or {}
        binding = (row.session_json.get("planning_provenance") or {}).get("business_binding") or {}
        if not binding.get("rule_key") or not binding.get("subject"):
            if report.get("release_verdict") == "NO_GO":
                return True
            continue
        key: tuple = (row.pack_slug, row.environment, binding["rule_key"], binding["subject"])
        if binding.get("origin") == "instruction":
            key += (binding.get("digest"),)
        checks = [
            check
            for r in report.get("sub_goal_results") or []
            for check in ((r.get("evidence") or {}).get("business_result") or {}).get("checks", [])
        ]
        if report.get("release_verdict") == "NO_GO":
            failed = {check["id"] for check in checks if check["status"] == "FAIL"}
            if not failed or not failed <= verified[key]:
                return True
        elif report.get("release_verdict") == "GO":
            verified[key].update(check["id"] for check in checks if check["status"] == "PASS")
    return False
