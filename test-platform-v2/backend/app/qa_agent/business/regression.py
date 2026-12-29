"""Freeze original expectations and graph identity, never copy observed field values."""

from __future__ import annotations

from sqlalchemy import select

from app.core.exceptions import APIException
from app.models.qa_governance import QaOrchestrationSessionRecord
from app.qa_agent.business.contracts import FrozenPlan
from app.qa_agent.business.execution import run_business
from app.qa_agent.business.registry import invalid, verify_plan
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.runner import RunExecutionResult
from app.qa_agent.schema import AssertionSpec, StepSpec, SuiteSpec


def _step(plan: FrozenPlan) -> StepSpec:
    rule = plan.definition
    assertions = [
        AssertionSpec(kind="status_in", expected=[200], message="所有业务来源均须完整响应"),
        AssertionSpec(kind="body_not_truncated", message="完整读取和翻页"),
        AssertionSpec(
            kind="json_path_eq",
            path=rule.identity,
            expected=plan.subject,
            oracle_ref="subject",
            message="对象身份与请求一致",
        ),
    ]
    for c in rule.checks:
        scalar = c.kind == "eq" and c.expected is not None and c.source == rule.sources[0].name
        assertions.append(
            AssertionSpec(
                kind="json_path_eq" if scalar else "business_check",
                path=c.field or c.source,
                oracle_ref=c.id,
                message=c.label,
                expected=c.expected if scalar else c.model_dump(mode="json", exclude_none=True),
            )
        )
    return StepSpec(id="BUSINESS", kind="business_check", title=rule.title, assertions=assertions)


def compile_suite(js: dict, suite_id: str, name: str, description: str) -> SuiteSpec:
    goals = js.get("sub_goals") or []
    if len(goals) != 1 or not goals[0].get("business_plan"):
        invalid("复合任务不可裁剪为单项业务断言", 422)
    if goals[0]["business_plan"].get("origin") == "journey":
        invalid("鉴权流程需要新会话和重新授权，不支持录制重放", 422)
    plan = FrozenPlan.model_validate(goals[0]["business_plan"])
    result = js["report"]["sub_goal_results"][0]["evidence"].get("business_result")
    if (
        not result
        or result.get("outcome") != "PASS"
        or plan.digest() != result.get("plan_digest")
        or plan.missing
        or any(c["status"] != "PASS" for c in result["checks"])
    ):
        invalid("不能固化缺失或未通过的业务断言", 422)
    return SuiteSpec(
        suite_id=suite_id,
        name=name,
        description=description,
        category="regression",
        tags=["business", "proof:" + js["session_id"]],
        environment=plan.environment,
        steps=[_step(plan)],
        business_plan=plan.model_dump(mode="json"),
    )


def validate_suite(db, project_id: int, pack, suite: SuiteSpec, env: str) -> tuple[KnowledgeScope, FrozenPlan]:
    from app.qa_agent.engine.runtime import agent_runtime

    if db is None or not suite.business_plan:
        invalid("缺少业务计划或审批上下文")
    source_id = next((tag[6:] for tag in suite.tags if tag.startswith("proof:")), "")
    row = db.scalar(
        select(QaOrchestrationSessionRecord).filter_by(
            project_id=project_id,
            session_id=source_id,
            pack_slug=pack.slug,
            environment=env,
        )
    )
    if (
        not row
        or row.state != "COMPLETED"
        or (row.session_json.get("report") or {}).get("release_verdict") != "GO"
        or env != suite.environment
    ):
        invalid("套件与已验证的原始任务范围不一致")
    expected = compile_suite(row.session_json, suite.suite_id, suite.name, suite.description)
    if stable_digest(suite.model_dump(mode="json", exclude_none=True)) != stable_digest(
        expected.model_dump(mode="json", exclude_none=True)
    ):
        invalid("原始业务断言或证据引用被修改，请重新执行后固化")
    artifact_id = row.session_json["report"]["sub_goal_results"][0]["evidence"]["business_result"]["artifact_id"]
    agent_runtime.get_run_artifact_file(db, project_id=project_id, run_id=source_id, artifact_id=artifact_id)
    scope = KnowledgeScope(project_id, pack.slug, row.version_id, env)
    plan = FrozenPlan.model_validate(suite.business_plan)
    verify_plan(db, scope, pack, plan)
    return scope, plan


def run_suite(db, project_id, pack, suite, environment, run_id, *, factory=None, cancelled=None, artifacts_root=None):
    try:
        scope, plan = validate_suite(db, project_id, pack, suite, environment)
        result = run_business(
            db,
            pack,
            scope,
            run_id,
            plan.model_dump(mode="json"),
            http_client_factory=factory,
            cancelled=cancelled,
            artifacts_root=artifacts_root,
        )
        outcome = "CANCELED" if cancelled and cancelled() else result["outcome"]
    except (APIException, ValueError) as exc:
        outcome = "BLOCKED"
        result = {"reason": exc.msg if isinstance(exc, APIException) else "套件计划或来源格式不合法"}
    rows = [
        {
            "case_id": c["id"],
            "title": c["label"],
            "outcome": c["status"],
            "reason": c.get("reason", ""),
            "detail": c,
            "assertions": [c],
        }
        for c in result.get("assertions", [])
        if "id" in c
    ]
    if not rows:
        rows = [{"case_id": "BUSINESS", "title": suite.name, "outcome": outcome, "reason": result["reason"]}]
    counts = [sum(r["outcome"] == status for r in rows) for status in ("PASS", "FAIL", "BLOCKED")]
    return RunExecutionResult(
        outcome,
        len(rows),
        *counts,
        cases=rows,
        artifacts=result.get("artifacts", []),
        summary={
            "teardown_verified": True,
            "business_result": result.get("business_result"),
            "reason": result["reason"],
            "evidence_mode": "replay" if factory else "live",
        },
    )
