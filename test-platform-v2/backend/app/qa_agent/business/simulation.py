"""Read-only, non-authoritative impact preview on an earlier evidence projection."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.qa_agent.business.contracts import Definition, FrozenPlan
from app.qa_agent.business.evaluate import evaluate
from app.qa_agent.business.execution import recompute
from app.qa_agent.business.learning import run_for_scope
from app.qa_agent.business.observations import replay_reader
from app.qa_agent.business.registry import current, dependency_digest, impact, invalid, resolve, revision
from app.qa_agent.engine.knowledge_scope import KnowledgeScope


def _trial(db, scope, run_id, candidate):
    import json
    from app.qa_agent.engine.runtime import agent_runtime

    row = run_for_scope(db, scope, run_id)
    prev = recompute(db, scope.project_id, run_id, use_current=False)["result"]
    original = FrozenPlan.model_validate(row.session_json["sub_goals"][0]["business_plan"])
    if original.definition.rule_key != candidate.rule_key:
        invalid("原始证据与候选无关")
    after = Definition.model_validate(candidate.definition)
    if (
        original.definition.sources != after.sources
        or original.definition.lines != after.lines
        or original.definition.identity != after.identity
        or original.definition.line_key != after.line_key
        or not original.subject.startswith(after.subject_prefix)
    ):
        invalid("取证路径已改变，需在新契约上重新实测")
    plan = original.model_copy(update={"definition": after, "revision": candidate.id})
    result = row.session_json["report"]["sub_goal_results"][0]["evidence"]["business_result"]
    path, _ = agent_runtime.get_run_artifact_file(
        db, project_id=scope.project_id, run_id=run_id, artifact_id=result["artifact_id"]
    )
    simulated = evaluate(plan, replay_reader(json.loads(path.read_text(encoding="utf8"))))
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
    return {"run_id": run_id, "before": prev["outcome"], "after": simulated["outcome"], "changes": changes}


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
            items.append(_trial(db, scope, run_id, row))
        except APIException as exc:
            items.append({"run_id": run_id, "reason": exc.msg})
        except (ValueError, OSError, IndexError, KeyError, TypeError):
            items.append({"run_id": run_id, "reason": "缺少有效快照，请重新实测"})
    return {
        "candidate": row.id,
        "items": items,
        "total": affected["run_count"],
        "flipped": sum(bool(s.get("after")) and s["before"] != s["after"] for s in items),
        "unavailable": sum("reason" in s for s in items),
    }
