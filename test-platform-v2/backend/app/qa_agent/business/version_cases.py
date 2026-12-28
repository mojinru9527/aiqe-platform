"""Bind version requirements and their retests to the same programs as the NL workspace."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.qa_governance import QaEvalRevision
from app.qa_agent.business.planning import decide
from app.qa_agent.business.registry import invalid
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.eval_revision import EvalCaseItem, EvalSuiteRevision, _compute_coverage, _seal_revision
from app.qa_agent.pack_loader import stable_digest


def bindings(db: Session, scope: KnowledgeScope, pack, points) -> dict[str, dict]:
    if not pack:
        return {}
    choices = {}
    for pt in points:
        result = decide(db, pack, scope, pt.text)
        if result:
            choices[pt.point_id] = result
    return choices


def bind_revision(rev: EvalSuiteRevision, choices: dict[str, dict], *, previous=None, explicit_playbooks=None):
    if not choices:
        return rev
    cases = []
    applied = list(rev.pack_rules_applied)
    old = {c.case_id: c for c in previous.cases} if previous else {}
    for pt in rev.requirement_points:
        result = choices.get(pt.point_id)
        if not result:
            continue
        plan = result.get("plan") or {}
        binding = result.get("business_binding") or {}
        steps = [f"核对 {s['name']} · {s['path']}" for s in binding.get("sources", [])]
        checks = [c["label"] for c in binding.get("checks", [])]
        message = result.get("error") or result.get("prompt") or "、".join(binding.get("missing", []))
        oracle = {
            "verifiability": "business_check",
            "business_plan": plan,
            "business_binding": binding,
            "block_reason": message,
            "expected_behavior": message or "、".join(checks),
            "instruction": pt.text,
        }
        cid = "FUNC-" + pt.point_id
        prior = old.get(cid)
        if binding.get("revision"):
            applied.append(binding["revision"])
        if prior and prior.oracle == oracle and prior.priority == pt.priority and prior.diff_status != "DEPRECATED":
            cases.append(prior.model_copy(update={"diff_status": "UNCHANGED"}))
        else:
            cases.append(
                EvalCaseItem(
                    case_id=cid,
                    priority=pt.priority,
                    title=pt.text[:150],
                    requirement_ref=pt.point_id,
                    preconditions=message or f"规则 {binding.get('title')} · {binding.get('subject')}",
                    steps=steps + checks or [message],
                    oracle=oracle,
                    status="STALE_NEED_RETEST" if prior else "NOT_RUN",
                    diff_status="MODIFIED" if prior else "ADDED",
                    previous_oracle=prior.oracle if prior else None,
                    blocks_release=True,
                )
            )
    bound_all = len(choices) == len(rev.requirement_points)
    for case in rev.cases:
        if case.requirement_ref in choices:
            continue
        if bound_all and (
            (case.playbook_id and case.playbook_id not in (explicit_playbooks or []))
            or case.case_id.startswith(("CROSS-", "FUNC-LIFE-", "FUNC-UI-", "FUNC-ADMIN-"))
        ):
            continue
        cases.append(case)
    updated = rev.model_copy(
        update={
            "cases": cases,
            "coverage": _compute_coverage(rev.requirement_points, cases),
            "pack_rules_applied": list(dict.fromkeys(applied)),
            "clarification_questions": [] if bound_all else rev.clarification_questions,
            "selected_playbooks": list(explicit_playbooks or []) if bound_all else rev.selected_playbooks,
            "diff_summary": {
                k: sum(c.diff_status == k for c in cases) for k in ("UNCHANGED", "MODIFIED", "ADDED", "DEPRECATED")
            },
        }
    )
    return _seal_revision(updated)


def server_revision(db: Session, project_id: int, raw: dict) -> EvalSuiteRevision:
    """Diff must not inherit a fabricated case/pass from the request body."""
    supplied = EvalSuiteRevision.model_validate(raw)
    row_id = raw.get("id") or raw.get("revision_id")
    rows = select(QaEvalRevision).filter_by(
        project_id=project_id,
        pack_slug=supplied.pack_slug,
        version_code=supplied.version_code,
        revision=supplied.revision,
    )
    if row_id:
        rows = rows.filter_by(id=row_id)
    for row in db.scalars(rows):
        saved = EvalSuiteRevision.model_validate(row.revision_json)
        if saved.model_dump(mode="json") == supplied.model_dump(mode="json"):
            return saved
    invalid("找不到匹配的原始修订，或内容已变化，请读取最新服务端版本")


def protect_cases(existing: dict[str, dict], incoming: list[dict]) -> None:
    protected = {
        cid for cid, row in existing.items() if (row.get("oracle") or {}).get("verifiability") == "business_check"
    }
    for item in incoming:
        if not isinstance(item, dict):
            continue
        key = item.get("case_id")
        if key in protected:
            if any(
                item.get(field) != existing[key].get(field)
                for field in (
                    "title",
                    "oracle",
                    "steps",
                    "requirement_ref",
                    "diff_status",
                    "blocks_release",
                    "priority",
                )
            ):
                invalid("业务断言由已评审的关系生成，请通过知识库修订后再生成用例")
            protected.remove(key)
        elif (item.get("oracle") or {}).get("business_plan") or (item.get("oracle") or {}).get(
            "verifiability"
        ) == "business_check":
            invalid("请通过需求分析生成受控业务检查")
    if protected:
        invalid("不能通过行内编辑删除业务检查，请重新分析需求")


def run_selected(db: Session, row, rev, selected: set[str], *, environment: str, factory) -> dict[str, dict[str, Any]]:
    """Execute first, outside the aggregate round's write transaction. Each run has a downloadable proof."""
    from app.qa_agent.engine.runtime import agent_runtime

    result = {}
    for item in rev.cases:
        if (
            item.case_id not in selected
            or item.diff_status == "DEPRECATED"
            or item.oracle.get("verifiability") != "business_check"
        ):
            continue
        if any(
            pt.point_id == item.requirement_ref and pt.dev_status == "IN_DEVELOPMENT" for pt in rev.requirement_points
        ):
            continue
        created = agent_runtime.start_run(
            db,
            project_id=row.project_id,
            user_id=0,
            pack_slug=rev.pack_slug,
            version_id=row.version_id,
            revision_id=row.id,
            case_ids=[item.case_id],
            instruction="",
            environment=environment,
            http_client_factory=factory,
            sync_mode=True,
        )
        snap = agent_runtime.get_run_snapshot(db, project_id=row.project_id, run_id=created["run_id"])
        steps = (snap.get("report") or {}).get("sub_goal_results", [])
        if len(steps) != 1 or steps[0]["mode"] != "business_check":
            invalid("业务检查未返回完整报告")
        step = steps[0]
        result[item.case_id] = {
            "run_id": created["run_id"],
            "outcome": step["outcome"],
            "reason": step["reason"],
            "duration_ms": step["duration_ms"],
            "findings": snap["report"]["findings"],
            "checks": (step["evidence"].get("business_result") or {}).get("checks") or [],
            "digest": stable_digest(item.oracle),
        }
    return result
