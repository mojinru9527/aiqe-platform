"""Read-only, non-authoritative impact preview on an earlier evidence projection."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.qa_agent.business.contracts import Definition
from app.qa_agent.business.evaluate import evaluate
from app.qa_agent.business.execution import load_frozen, require_same_projection
from app.qa_agent.business.observations import replay_reader
from app.qa_agent.business.registry import build_plan, current, dependency_digest, impact, invalid, resolve, revision
from app.qa_agent.engine.knowledge_scope import KnowledgeScope


def _trial(db, scope, run_id, pack, parent, candidate):
    frozen_scope, original, historical, stored = load_frozen(db, scope.project_id, run_id)
    if frozen_scope != scope or original.definition.rule_key != candidate.rule_key or not original.revision:
        invalid("原始证据与候选无关")
    # Compare the proposed edit to its live parent, not to every earlier policy
    # that may have been used to collect this observation.
    baseline = build_plan(db, scope, pack, parent, original.subject)
    after = Definition.model_validate(candidate.definition)
    require_same_projection(original, baseline.definition)
    require_same_projection(original, after)
    plan = baseline.model_copy(update={"definition": after, "revision": candidate.id})
    prev = historical if original.revision == parent.id else evaluate(baseline, replay_reader(stored))
    simulated = evaluate(plan, replay_reader(stored))
    old = {c["id"]: c for c in prev["checks"]}
    new = {c["id"]: c for c in simulated["checks"]}
    changes = []
    for key in sorted(old.keys() | new.keys()):
        before, now = old.get(key, {}), new.get(key, {})
        if any(before.get(k) != now.get(k) for k in ("expected", "actual", "status")):
            changes.append(
                {
                    "check_id": key,
                    "before": before.get("status"),
                    "after": now.get("status"),
                    "actual": now.get("actual"),
                    "expected": now.get("expected"),
                }
            )
    return {
        "run_id": run_id,
        "original_revision": original.revision,
        "original": historical["outcome"],
        "before": prev["outcome"],
        "after": simulated["outcome"],
        "changes": changes,
    }


def simulate(db: Session, scope: KnowledgeScope, revision_id: str) -> dict:
    pack = resolve(db, scope)
    row = revision(db, scope, revision_id)
    parent = current(db, scope, row.rule_key)
    if row.status != "pending" or not parent or row.parent_id != parent.id:
        invalid("仅可对当前基线的待审变更进行试算")
    if row.provenance["binding_digest"] != dependency_digest(
        db, scope, pack, Definition.model_validate(row.definition)
    ):
        invalid("候选依赖已变化")
    affected = impact(db, scope, row.rule_key)
    items = []
    for run_id in affected["run_ids"]:
        try:
            items.append(_trial(db, scope, run_id, pack, parent, row))
        except APIException as exc:
            items.append({"run_id": run_id, "reason": exc.msg})
        except (ValueError, OSError, IndexError, KeyError, TypeError):
            items.append({"run_id": run_id, "reason": "缺少有效快照，请重新实测"})
    return {
        "candidate": row.id,
        "baseline": parent.id,
        "historical_flipped": sum(bool(s.get("after")) and s["original"] != s["after"] for s in items),
        "items": items,
        "total": affected["run_count"],
        "flipped": sum(bool(s.get("after")) and s["before"] != s["after"] for s in items),
        "unavailable": sum("reason" in s for s in items),
    }
