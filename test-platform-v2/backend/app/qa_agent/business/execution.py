"""One adapter for natural-language runs, saved suites and historical recomputation."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.qa_agent.business.contracts import Definition, FrozenPlan
from app.qa_agent.business.evaluate import assertion_title, evaluate
from app.qa_agent.business.observations import Collector, replay_reader
from app.qa_agent.business.registry import build_plan, current, invalid, verify_plan
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.runner import ArtifactRecorder
from app.qa_agent.schema import ProjectPackConfig


def blocked(reason: str) -> dict:
    return {
        "outcome": "BLOCKED",
        "reason": reason,
        "teardown_verified": True,
        "assertions": [{"label": "可执行性", "status": "BLOCKED", "reason": reason, "passed": False}],
    }


def _record_projection(recorder: ArtifactRecorder, snapshot: dict, digest: str) -> dict | None:
    """Retain collector-generated provenance while redacting every value from the target."""
    cleaned = recorder.redact_json(snapshot)

    def preserve(target: dict, field: str, value: str, pattern: str) -> None:
        # Hex digests can contain substrings resembling telephone numbers.
        # Never restore user fields (including a "sha256" in an API result row).
        if re.fullmatch(pattern, value) and not any(s and s in value for s in recorder.secrets):
            target[field] = value

    for key, packet in snapshot.items():
        target = cleaned[key]
        if key == packet["id"]:
            preserve(target, "id", key, r"[a-f0-9]{24}")
        if "screenshot" in packet:
            preserve(target, "screenshot", packet["screenshot"], r"art-[a-f0-9]{32}")
        for page, safe_page in zip(packet["pages"], target["pages"], strict=True):
            preserve(safe_page, "sha256", page["sha256"], r"[a-f0-9]{64}")

    if stable_digest(cleaned) != digest:
        return None
    raw = json.dumps(cleaned, ensure_ascii=False, indent=2, default=str).encode()
    return recorder.save_bytes("business", "observations.json", "business_observations", "application/json", raw)


def run_business(
    db: Session,
    pack: ProjectPackConfig,
    scope: KnowledgeScope,
    run_id: str,
    raw: dict,
    *,
    http_client_factory=None,
    cancelled=None,
    progress=None,
    artifacts_root: Path | None = None,
) -> dict:
    try:
        plan = FrozenPlan.model_validate(raw)
        if plan.missing:
            return blocked("；".join(plan.missing))
        verify_plan(db, scope, pack, plan)
    except APIException as exc:
        return blocked(exc.msg)
    except ValueError:
        return blocked("冻结计划格式无效")
    recorder = ArtifactRecorder(run_id, artifacts_root=artifacts_root)
    collector = Collector(
        pack, plan, factory=http_client_factory, recorder=recorder, cancelled=cancelled, progress=progress
    )
    evaluated = evaluate(plan, collector)
    if cancelled and cancelled():
        return blocked("任务已取消")
    # Re-read the review state after IO. A mid-run revocation must not become GO.
    db.expire_all()
    try:
        from app.qa_agent.business.registry import resolve

        verify_plan(db, scope, resolve(db, scope), plan)
    except APIException as exc:
        return blocked(exc.msg)
    snapshot = evaluated.pop("snapshots")
    if plan.origin == "sampled":
        from app.qa_agent.business.sampled import corroborate

        evaluated["corroborated"] = corroborate(plan, snapshot, evaluated["checks"])
    evidence = _record_projection(recorder, snapshot, evaluated["evidence_digest"])
    if evidence is None:
        return blocked("字段脱敏后无法重算，需改用非敏感的业务标识")
    evaluated["artifact_id"] = evidence["id"]
    assertions = []
    for check in evaluated["checks"]:
        item = {**check, "label": assertion_title(check), "artifact_id": evidence["id"]}
        item["passed"] = check["status"] == "PASS"
        if check["status"] == "BLOCKED" and (detail := evaluated["diagnostics"].get(check["id"])):
            item["reason"] = detail
        item["message"] = item.get("reason", item["label"])
        assertions.append(item)
    failed = [c for c in assertions if c["status"] == "FAIL"]
    missing = [c for c in assertions if c["status"] == "BLOCKED"]
    counts = evaluated["counts"]
    reason = f"通过 {counts['PASS']}，失败 {counts['FAIL']}，缺证 {counts['BLOCKED']}"
    examples = [f"{c['label']} · 应为 {c.get('expected')}，实测 {c.get('actual')}"[:250] for c in failed]
    examples += [f"{c['label']} · {c['reason']}" for c in missing]
    if examples:
        reason += "。 " + "；".join(examples[:4])
    return {
        "outcome": evaluated["outcome"],
        "reason": reason,
        "teardown_verified": True,
        "assertions": assertions,
        "artifacts": recorder.records,
        "evidence_refs": [evidence["id"]],
        "business_result": evaluated,
        "summary": {"verified_checks": counts["PASS"], "check_count": len(assertions)},
    }


def load_frozen(db: Session, project_id: int, run_id: str) -> tuple[KnowledgeScope, FrozenPlan, dict, dict]:
    """Read one projection, verify its scope, digest and reproducibility before comparing any revisions."""
    from app.qa_agent.engine.runtime import agent_runtime

    snap = agent_runtime.get_run_snapshot(db, project_id=project_id, run_id=run_id)
    data = snap["session"]
    goals = data.get("sub_goals") or []
    if len(goals) != 1 or not goals[0].get("business_plan"):
        invalid("该任务没有单一、可重算的检查计划", 422)
    if goals[0]["business_plan"].get("origin") == "journey":
        invalid("鉴权流程需要新会话和重新授权，不支持录制重放", 422)
    original = FrozenPlan.model_validate(goals[0]["business_plan"])
    scope = KnowledgeScope(project_id, snap["pack_slug"], snap["version_id"], snap["environment"])
    if scope != KnowledgeScope(original.project_id, original.pack_slug, original.version_id, original.environment):
        invalid("任务范围不匹配")
    report = (snap.get("report") or {}).get("sub_goal_results") or []
    result = (report[0].get("evidence") or {}).get("business_result") if report else None
    if not result or result.get("plan_digest") != original.digest():
        invalid("缺少冻结证据或摘要不匹配")
    file, _ = agent_runtime.get_run_artifact_file(
        db, project_id=project_id, run_id=run_id, artifact_id=result["artifact_id"]
    )
    stored = json.loads(file.read_text(encoding="utf8"))
    if stable_digest(stored) != result.get("evidence_digest"):
        invalid("历史证据摘要不匹配")
    previous = evaluate(original, replay_reader(stored))
    previous.pop("snapshots")
    if previous["outcome"] != result["outcome"] or stable_digest(previous["checks"]) != stable_digest(result["checks"]):
        invalid("冻结重算不一致，需核对历史证据")
    return scope, original, previous, stored


def comparison_changed(before: dict, after: dict) -> bool:
    # JSON booleans and numbers must remain distinct even when both checks block.
    fields = ("status", "expected", "actual")
    return stable_digest([before.get(k) for k in fields]) != stable_digest([after.get(k) for k in fields])


def require_same_projection(original: FrozenPlan, target: Definition) -> None:
    if (
        stable_digest([s.model_dump(mode="json") for s in original.definition.sources])
        != stable_digest([s.model_dump(mode="json") for s in target.sources])
        or original.definition.lines != target.lines
        or original.definition.identity != target.identity
        or original.definition.line_key != target.line_key
        or not original.subject.startswith(target.subject_prefix)
    ):
        invalid("关联路径或来源结构已变更，请重新采集证据")


def recompute(db: Session, project_id: int, run_id: str, *, use_current: bool) -> dict[str, Any]:
    """Never refresh external data during what-if analysis."""
    from app.qa_agent.business.registry import resolve

    scope, original, result, stored = load_frozen(db, project_id, run_id)
    calculated = result
    if use_current and original.origin == "sampled":
        from app.qa_agent.business.sampled import learned_plan

        latest = learned_plan(db, scope, resolve(db, scope), original.source_text)
        if not latest:
            invalid("原先的采样关系已撤销")
        plan = latest[0]
        require_same_projection(original, plan.definition)
        if plan.binding_digest != original.binding_digest or plan.subject != original.subject:
            invalid("采样依赖发生变化，请重新采集证据")
        calculated = evaluate(plan, replay_reader(stored))
        calculated.pop("snapshots")
    elif use_current and original.revision:
        active = current(db, scope, original.definition.rule_key)
        if not active:
            invalid("没有生效中的对应规则")
        plan = build_plan(db, scope, resolve(db, scope), active, original.subject)
        require_same_projection(original, plan.definition)
        calculated = evaluate(plan, replay_reader(stored))
        calculated.pop("snapshots")
    before = {c["id"]: c for c in result["checks"]}
    after = {c["id"]: c for c in calculated["checks"]}
    changed = [
        key for key in sorted(set(before) | set(after)) if comparison_changed(before.get(key, {}), after.get(key, {}))
    ]
    return {
        "run_id": run_id,
        "original_revision": original.revision,
        "use_current": use_current,
        "changed": changed,
        "original_outcome": result["outcome"],
        "result": calculated,
    }
