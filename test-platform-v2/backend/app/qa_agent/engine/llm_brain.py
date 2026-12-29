"""LLM-First Senior QA Brain (Eval Design, Clarifications & Multimodal Root-Cause).

Always prefers the configured LLM / VLM (`app.services.ai_client`) grounded in the active
Project Pack's business rules, knowledge docs, and OpenAPI catalog. Reports explicit
`generation_mode` (`LLM_FIRST` vs `DETERMINISTIC_FALLBACK`) and `degraded_reason` — never
pretending a regex template was produced by an LLM.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Sequence
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.qa_agent.eval_depth import ClarificationQuestion
from app.qa_agent.eval_revision import CaseDimension, EvalCaseItem, RequirementPoint
from app.qa_agent.root_cause_drilldown import (
    DiagnosticStepRecord,
    RootCauseCategory,
    RootCauseDefectCard,
    run_root_cause_drilldown,
)
from app.qa_agent.schema import ProjectPackConfig
from app.services import ai_client

_VALID_DIMENSIONS: frozenset[str] = frozenset(
    {
        "functional",
        "lifecycle_ui",
        "admin_ops",
        "domain_cross",
        "security",
        "concurrency",
        "i18n",
        "input_boundary",
        "resilience",
        "media",
        "rate_limit",
    }
)
_VALID_PRIORITIES: frozenset[str] = frozenset({"P0", "P1", "P2"})
_VALID_CLR_CATS: frozenset[str] = frozenset(
    {"spec_source", "time_boundary", "payment", "domain_scope", "admin_ops", "contract_oracle"}
)
_VALID_RC_CATS: frozenset[str] = frozenset(
    {
        "MISSING_OPTIMISTIC_LOCK",
        "RATE_LIMIT_MISCONFIGURED",
        "SECURITY_HEADER_OR_COOKIE_GAP",
        "VALIDATION_SCHEMA_OR_TRACE_LEAK",
        "WS_PROTOCOL_OR_RECONNECT_ERROR",
        "BACKEND_5XX_INTERNAL_ERROR",
        "AUTH_OR_PERMISSION_BOUNDARY",
        "CONFIG_RULE_MISMATCH",
        "UNKNOWN_ASSERTION_FAILURE",
    }
)
_VALID_EXEC_HINTS: frozenset[str] = frozenset(
    {
        "browser_vlm",
        "api_multi_role",
        "code_act",
        "mobile_device",
        "redline_guardrail",
        "http_endpoint",
        "http_reachability",
        "browser_or_manual",
    }
)

_EVAL_SYSTEM_PROMPT = """你是一名资深测试架构师（Senior QA Architect）。请根据输入的需求条目、项目私有业务规则、领域知识与变更文件，设计可执行的结构化评测用例与上线前关键澄清问题。

必须只返回一个合法 JSON 对象，结构如下：
{
  "cases": [
    {
      "case_id": "简短唯一大写ID，如 FUNC-REQ-01 / LIFE-EXP-01 / CROSS-RULE-01",
      "dimension": "functional|lifecycle_ui|admin_ops|domain_cross|security|concurrency|i18n|input_boundary|resilience|media|rate_limit",
      "priority": "P0|P1|P2",
      "title": "清晰的中文测试标题",
      "preconditions": "前置条件与账号角色",
      "steps": ["可执行步骤1", "可执行步骤2"],
      "oracle": {
        "expected_behavior": "可证伪的预期结果",
        "verifiability": "browser_vlm|api_multi_role|code_act|mobile_device|redline_guardrail|http_endpoint",
        "execution_hint": "browser_vlm|api_multi_role|code_act|mobile_device|redline_guardrail|http_endpoint",
        "roles": ["普通用户"],
        "target_paths": []
      },
      "requirement_ref": "对应的 REQ-xx，跨规则可留空"
    }
  ],
  "clarification_questions": [
    {
      "question_id": "CLR-01",
      "category": "spec_source|time_boundary|payment|domain_scope|admin_ops|contract_oracle",
      "severity": "BLOCKER|WARN",
      "question": "需要研发/产品在冻结基线前明确的具体问题",
      "why_it_matters": "为什么遗漏会导致线上事故或测试无法判定"
    }
  ]
}

要求：
- 每个需求条目至少有 1 条对应 `requirement_ref` 的核心用例；总用例数控制在 8~16 条高价值原子用例以内，步骤简明扼要，避免冗余长篇叙述导致输出截断。
- 仅当原始需求只问接口是否可达时，才将匹配的真实接口路径写入 `oracle.target_paths` 并设为 `http_endpoint`。业务字段、角色和关联关系必须逐项取证。缺少业务规则时标为待核验。
- 涉及状态机、权限越权、多角色/跨系统一致性、资金红线、缓存 TTL、移动端 RTL 或并发乐观锁时，主动拆分原子可判定用例。
- 禁止编造未经提供的内部域名或凭据。"""

_ROOT_CAUSE_SYSTEM_PROMPT = """你是一名资深灰盒测试诊断工程师。结合失败现象、HTTP 状态、脱敏响应头、响应体、Console/WS 错误与可选截图，输出精准的根因缺陷卡片 JSON：
{
  "root_cause_category": "MISSING_OPTIMISTIC_LOCK|RATE_LIMIT_MISCONFIGURED|SECURITY_HEADER_OR_COOKIE_GAP|VALIDATION_SCHEMA_OR_TRACE_LEAK|WS_PROTOCOL_OR_RECONNECT_ERROR|BACKEND_5XX_INTERNAL_ERROR|AUTH_OR_PERMISSION_BOUNDARY|CONFIG_RULE_MISMATCH|UNKNOWN_ASSERTION_FAILURE",
  "severity": "P0|P1|P2",
  "root_cause_summary": "一句直击根因的中文结论（禁止泛泛复述失败现象）",
  "fix_suggestion": "具体可执行的工程修复建议",
  "confidence": 0.85
}"""

_MISSION_PLAN_SYSTEM_PROMPT = """你是资深 AI 测试架构师。请结合用户自然语言测试指令、召回的项目知识片段、匹配接口与可用套件，制定精准且最小化的执行计划 JSON。

只返回合法 JSON 对象：
{
  "route": "react_custom|pack_v2_scenario|declarative_suite",
  "rationale": "一句中文说明为何选择该路由与命中了哪些关键知识",
  "sub_goals": [
    {
      "title": "简明中文子目标标题",
      "mode": "react_subgoal|pack_v2_scenario|declarative_suite",
      "target_ref": "如果选现有场景/套件则填真实ID；如果选 react_subgoal 则填 react:focused_probe",
      "instruction_excerpt": "给执行引擎的具体核验要点（引用命中的规则和接口）"
    }
  ]
}

规则：
- 仅当用户的意图**明确且完整**被某个现有场景或套件覆盖时，才选择 `pack_v2_scenario` 或 `declarative_suite`；
- 凡涉及响应头核查、敏感信息泄露、鉴权边界、特定单接口/新需求的检查，优先选择 `react_custom`（1~2 个精准子目标），严禁强行套用无关的大套件！
- `target_ref` 引用场景或套件时必须严格来自输入列表。"""


def _safe_pack_context(pack: ProjectPackConfig | None, query: str) -> tuple[str, list[dict[str, Any]]]:
    if pack is None:
        return "", []
    try:
        from app.qa_agent.react_agent import (
            _search_catalog,
            load_pack_api_catalog,
            load_pack_knowledge_context,
        )

        knowledge = load_pack_knowledge_context(pack, max_chars=4000)
        catalog = load_pack_api_catalog(pack)
        endpoints = _search_catalog(catalog, query, limit=12) if catalog else []
        return knowledge, endpoints
    except Exception:
        return "", []


def _normalize_llm_case(raw: dict[str, Any], idx: int, valid_req_ids: set[str]) -> EvalCaseItem | None:
    title = str(raw.get("title") or "").strip()
    if not title:
        return None
    cid = str(raw.get("case_id") or f"LLM-CASE-{idx:02d}").strip()[:80]
    dim_raw = str(raw.get("dimension") or "functional").strip()
    dim: CaseDimension = dim_raw if dim_raw in _VALID_DIMENSIONS else "functional"  # type: ignore[assignment]
    prio_raw = str(raw.get("priority") or "P1").strip().upper()
    prio: Literal["P0", "P1", "P2"] = prio_raw if prio_raw in _VALID_PRIORITIES else "P1"  # type: ignore[assignment]
    raw_steps = raw.get("steps")
    steps = [str(s).strip() for s in raw_steps if str(s).strip()][:10] if isinstance(raw_steps, list) else []
    oracle_raw = raw["oracle"] if isinstance(raw.get("oracle"), dict) else {}
    oracle = dict(oracle_raw)
    hint = str(oracle.get("execution_hint") or oracle.get("verifiability") or "browser_vlm").strip()
    if hint not in _VALID_EXEC_HINTS:
        hint = "browser_vlm"
    if isinstance(oracle.get("roles"), list):
        oracle.setdefault("required_roles", [r for r in oracle["roles"] if r not in ("游客", "未登录游客", "匿名", "anonymous")])
    oracle["execution_hint"] = hint
    oracle.setdefault("verifiability", hint)
    oracle.setdefault("expected_behavior", title)
    req_ref = str(raw.get("requirement_ref") or "").strip()
    if req_ref and req_ref not in valid_req_ids:
        req_ref = ""
    return EvalCaseItem(
        case_id=cid,
        dimension=dim,
        priority=prio,
        title=title[:220],
        preconditions=str(raw.get("preconditions") or "").strip()[:500],
        steps=steps or [f"执行核验：{title[:120]}"],
        oracle=oracle,
        requirement_ref=req_ref,
        status="NOT_RUN",
        diff_status="ADDED",
        blocks_release=prio in ("P0", "P1"),
    )


def _normalize_llm_clarification(raw: dict[str, Any], idx: int) -> ClarificationQuestion | None:
    question = str(raw.get("question") or "").strip()
    if not question:
        return None
    cat_raw = str(raw.get("category") or "contract_oracle").strip()
    cat = cat_raw if cat_raw in _VALID_CLR_CATS else "contract_oracle"
    sev_raw = str(raw.get("severity") or "WARN").strip().upper()
    sev: Literal["BLOCKER", "WARN"] = "BLOCKER" if sev_raw == "BLOCKER" else "WARN"
    return ClarificationQuestion(
        question_id=str(raw.get("question_id") or f"CLR-LLM-{idx:02d}").strip()[:40],
        category=cat,  # type: ignore[arg-type]
        severity=sev,
        question=question[:500],
        why_it_matters=str(raw.get("why_it_matters") or "影响断言准确性与发布准出判断").strip()[:500],
    )


def _safe_resolve_ai_config(db: Session | None, project_id: int) -> Any | None:
    if db is None:
        return None
    try:
        return ai_client.resolve_config(db, project_id)
    except Exception:
        return None


def generate_eval_cases_with_llm(
    db: Session | None,
    project_id: int,
    *,
    pack: ProjectPackConfig | None,
    version_code: str,
    version_id: str | None = None,
    points: Sequence[RequirementPoint],
    changed_files: Sequence[str] = (),
    pack_business_rules: Sequence[dict[str, Any]] = (),
    source_doc_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate structured eval cases & clarifications via LLM, or honestly report fallback."""
    if _safe_resolve_ai_config(db, project_id) is None:
        return {
            "used_llm": False,
            "generation_mode": "DETERMINISTIC_FALLBACK",
            "model_used": "",
            "degraded_reason": "未配置可用 LLM 模型，已降级为确定性规则生成",
            "cases": [],
            "clarification_questions": [],
        }

    query_text = " ".join(p.text for p in points)[:400]
    knowledge_ctx, matched_endpoints = _safe_pack_context(pack, query_text)
    pack_slug = pack.slug if pack else ""

    from app.qa_agent.engine.flywheel import (
        load_approved_selector_overrides,
        load_effective_knowledge_rules,
    )

    effective_rules = load_effective_knowledge_rules(
        db, project_id=project_id, pack_slug=pack_slug, pack=pack, max_rules=None, version_id=version_id
    )
    selector_overrides = load_approved_selector_overrides(
        db, project_id=project_id, pack_slug=pack_slug, version_id=version_id
    )
    flywheel_rules = [
        r for r in effective_rules if r.get("source") in ("feedback_flywheel", "approved_heal", "manual_rule", "onboarding_review")
    ]
    merged_rules: list[dict[str, Any]] = []
    seen_rule_titles: set[str] = set()
    for r in [*effective_rules, *[br for br in pack_business_rules if isinstance(br, dict)]]:
        key = str(r.get("title") or r.get("name") or r.get("id") or "").strip().lower()
        if not key or key in seen_rule_titles:
            continue
        seen_rule_titles.add(key)
        merged_rules.append(r)

    from app.qa_agent.engine.knowledge_hub import retrieve_test_knowledge
    from app.services import ai_errors

    retrieval = retrieve_test_knowledge(db, project_id=project_id, pack=pack, query=query_text, top_k=8, version_id=version_id)
    priorities = {hit["id"]: idx for idx, hit in enumerate(retrieval["items"])}
    merged_rules.sort(key=lambda r: priorities.get(r.get("id"), 999))
    retrieved_knowledge = [
        {"title": it["title"], "source": it["source"], "snippet": str(it["snippet"])[:240]}
        for it in (retrieval.get("items") or [])[:6]
        if str(it.get("title") or "").strip().lower() not in seen_rule_titles
    ]
    compact_rules = [
        {
            "id": r.get("id", ""),
            "title": str(r.get("title") or "")[:140],
            "detail": str(r.get("detail") or "")[:220],
            "source": r.get("source", ""),
        }
        for r in merged_rules[:20]
    ]
    payload = {
        "pack_slug": pack_slug,
        "version_code": version_code,
        "requirement_points": [p.model_dump(mode="json") for p in points[:30]],
        "changed_files": list(changed_files[:25]),
        "business_rules": compact_rules,
        "retrieved_knowledge_chunks": retrieved_knowledge,
        "approved_selector_overrides": selector_overrides,
        "domain_knowledge_excerpt": knowledge_ctx[:1200],
        "matched_api_endpoints": (retrieval.get("matched_endpoints") or matched_endpoints)[:10],
        "source_doc_summary": dict(source_doc_summary or {}),
    }

    try:
        resp = ai_client.chat_completions_full(
            db,
            project_id,
            system_prompt=_EVAL_SYSTEM_PROMPT,
            user_message=json.dumps(payload, ensure_ascii=False),
            max_tokens=6000,
            temperature=0.2,
            json_mode=True,
        )
        raw_text = resp.get("content") or ""
        model_used = str(resp.get("model_name") or "")
        try:
            parsed = ai_client.parse_json_object(raw_text)
        except ai_client.AiClientResponseError:
            salvaged = ai_client.salvage_truncated_cases_json(raw_text) if resp.get("truncated") else None
            if salvaged is None:
                raise
            parsed = salvaged
    except Exception as exc:
        human_err = ai_errors.humanize_ai_error(exc)
        return {
            "used_llm": False,
            "generation_mode": "DETERMINISTIC_FALLBACK",
            "model_used": "",
            "degraded_reason": f"LLM 调用失败（{type(exc).__name__}: {human_err[:120]}），已降级为确定性规则生成",
            "cases": [],
            "clarification_questions": [],
        }

    valid_req_ids = {p.point_id for p in points}
    cases: list[EvalCaseItem] = []
    seen_ids: set[str] = set()
    for idx, raw_case in enumerate(parsed.get("cases") or [], start=1):
        if not isinstance(raw_case, dict):
            continue
        item = _normalize_llm_case(raw_case, idx, valid_req_ids)
        if item is not None and item.case_id not in seen_ids:
            seen_ids.add(item.case_id)
            cases.append(item)

    clarifications: list[ClarificationQuestion] = []
    seen_q: set[str] = set()
    for idx, raw_q in enumerate(parsed.get("clarification_questions") or [], start=1):
        if not isinstance(raw_q, dict):
            continue
        q = _normalize_llm_clarification(raw_q, idx)
        if q is not None and q.question_id not in seen_q:
            seen_q.add(q.question_id)
            clarifications.append(q)

    if not cases:
        return {
            "used_llm": False,
            "generation_mode": "DETERMINISTIC_FALLBACK",
            "model_used": model_used,
            "degraded_reason": "LLM 返回用例列表为空，已降级为确定性规则生成",
            "cases": [],
            "clarification_questions": clarifications,
        }

    return {
        "used_llm": True,
        "generation_mode": "LLM_FIRST",
        "model_used": model_used,
        "degraded_reason": "",
        "cases": cases,
        "clarification_questions": clarifications,
        "flywheel_rules_injected": len(flywheel_rules),
    }


def diagnose_root_cause_with_llm(
    db: Session | None,
    project_id: int,
    *,
    case_id: str,
    title: str,
    failure_reason: str,
    pack_slug: str = "",
    http_status: int = 0,
    response_headers: dict[str, str] | None = None,
    response_body: str = "",
    ws_frames: Sequence[dict[str, Any]] = (),
    console_errors: Sequence[Any] = (),
    screenshot_png: bytes | None = None,
    evidence_refs: Sequence[str] = (),
) -> RootCauseDefectCard:
    """Synthesize a grey-box RootCauseDefectCard via LLM/VLM, falling back cleanly to rules."""
    baseline = run_root_cause_drilldown(
        case_id=case_id,
        title=title,
        failure_reason=failure_reason,
        http_status=http_status,
        response_headers=response_headers,
        response_body=response_body,
        ws_frames=ws_frames,
        evidence_refs=evidence_refs,
    )
    if _safe_resolve_ai_config(db, project_id) is None:
        return baseline

    diag_payload: dict[str, Any] = {
        "case_id": case_id,
        "title": title,
        "failure_reason": failure_reason,
        "http_status": http_status,
        "response_headers": {k.lower(): str(v)[:200] for k, v in list((response_headers or {}).items())[:20]},
        "response_body_excerpt": (response_body or "")[:1200],
        "ws_frames_excerpt": list(ws_frames[:5]),
        "console_errors": [str(e)[:240] for e in list(console_errors)[:8]],
        "baseline_category": baseline.root_cause_category,
    }
    if pack_slug:
        from app.qa_agent.engine.flywheel import load_effective_knowledge_rules

        learned = [
            r
            for r in load_effective_knowledge_rules(db, project_id=project_id, pack_slug=pack_slug, max_rules=16)
            if r.get("source") in ("feedback_flywheel", "approved_heal")
        ][:8]
        if learned:
            diag_payload["learned_business_rules"] = learned
    images = None
    if screenshot_png:
        images = [
            {
                "mime_type": "image/png",
                "data_base64": base64.b64encode(screenshot_png).decode("ascii"),
            }
        ]

    try:
        resp = ai_client.chat_completions_full(
            db,
            project_id,
            system_prompt=_ROOT_CAUSE_SYSTEM_PROMPT,
            user_message=json.dumps(diag_payload, ensure_ascii=False),
            max_tokens=1000,
            temperature=0.1,
            json_mode=True,
            images=images,
        )
        parsed = ai_client.parse_json_object(resp.get("content") or "")
    except Exception:
        return baseline

    cat_raw = str(parsed.get("root_cause_category") or baseline.root_cause_category).strip()
    cat: RootCauseCategory = cat_raw if cat_raw in _VALID_RC_CATS else baseline.root_cause_category  # type: ignore[assignment]
    sev_raw = str(parsed.get("severity") or baseline.severity).strip().upper()
    sev: Literal["P0", "P1", "P2"] = sev_raw if sev_raw in _VALID_PRIORITIES else baseline.severity  # type: ignore[assignment]
    summary = str(parsed.get("root_cause_summary") or baseline.root_cause_summary).strip()[:500]
    fix = str(parsed.get("fix_suggestion") or baseline.fix_suggestion).strip()[:500]
    try:
        conf = max(0.0, min(1.0, float(parsed.get("confidence", baseline.confidence))))
    except (TypeError, ValueError):
        conf = baseline.confidence

    steps = list(baseline.diagnostic_steps)
    if len(steps) < 3:
        steps.append(
            DiagnosticStepRecord(
                step_no=len(steps) + 1,
                kind="error_body_ws_analysis",
                summary=f"LLM/VLM 综合诊断完成（model={resp.get('model_name') or 'configured'}, vlm={bool(images)}）",
                evidence={"category": cat, "confidence": conf, "used_vlm": bool(images)},
            )
        )
    return baseline.model_copy(
        update={
            "root_cause_category": cat,
            "severity": sev,
            "root_cause_summary": summary,
            "fix_suggestion": fix,
            "confidence": conf,
            "diagnostic_steps": steps[:3],
        }
    )


def plan_mission_with_knowledge(
    db: Session | None,
    project_id: int,
    *,
    pack: ProjectPackConfig,
    instruction: str,
    environment: str = "test",
    client_targets: list[str] | None = None,
    session_id: str | None = None,
    version_id: str | None = None,
    request_context: dict[str, Any] | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Retrieve unified knowledge, then plan via LLM while preserving all safety gates."""
    from app.qa_agent.engine.knowledge_hub import retrieve_test_knowledge
    from app.qa_agent.orchestrator import SubGoalSpec, understand_and_plan

    baseline = understand_and_plan(
        pack,
        instruction,
        environment=environment,
        client_targets=client_targets,
        session_id=session_id,
    )
    retrieval = retrieve_test_knowledge(db, project_id=project_id, pack=pack, query=instruction, top_k=8,
                                        version_id=version_id, environment=environment)
    hits_brief = [
        {"id": it["id"], "title": it["title"], "source": it["source"], "score": it["score"]}
        for it in (retrieval.get("items") or [])[:6]
    ]
    base_prov: dict[str, Any] = {
        "mode": "DETERMINISTIC_FALLBACK",
        "model_used": "",
        "degraded_reason": "",
        "rationale": "",
        "knowledge_hits": hits_brief,
        "scope": {"project_id": project_id, "pack_slug": pack.slug, "environment": environment, "version_id": version_id},
        "knowledge_snapshot": retrieval["items"], "relations": retrieval.get("relations", []),
        "matched_endpoints_count": len(retrieval.get("matched_endpoints") or ()),
        "stats": dict(retrieval.get("stats") or {}),
    }

    # Never override a production write block gate with an LLM plan
    if any(q.question_id == "prod_write_blocked" for q in baseline.clarifications if q.blocking):
        base_prov["degraded_reason"] = "触发生产只读保护门禁，未交由 LLM 改写计划"
        return baseline, base_prov

    # Bind a signed-off service flow before asking the operator to confirm its exact scope.
    if db is not None and environment == "test" and any(
        q.question_id == "confirm_stateful_scope" for q in baseline.clarifications
    ):
        from app.qa_agent.business.journeys import decide_journey
        from app.qa_agent.business.planning import apply_decision
        from app.qa_agent.engine.knowledge_scope import KnowledgeScope

        scope = KnowledgeScope(project_id, pack.slug, version_id, environment)
        if any(word in instruction for word in ("交易沙箱", "知识图谱", "状态机", "只读", "只查", "复盘", "跨服务", "回滚", "恢复原状", "收藏", "关注", "订阅")) or str((request_context or {}).get("rule_key", "")).startswith("journey_"):
            decision = decide_journey(db, scope, pack, instruction, request_context or {}, client_targets)
            if decision:
                apply_decision(baseline, decision, base_prov)
                return baseline, base_prov

    if db is not None and not any(q.blocking and not q.resolved and q.question_id in (
            "confirm_prod_canary", "confirm_stateful_scope") for q in baseline.clarifications):
        from app.qa_agent.business.planning import apply_decision, decide
        from app.qa_agent.engine.knowledge_scope import KnowledgeScope

        decision = decide(db, pack, KnowledgeScope(project_id, pack.slug, version_id, environment),
                          instruction, targets=client_targets, context=request_context)
        if decision:
            apply_decision(baseline, decision, base_prov)
            return baseline, base_prov

    ai_cfg = _safe_resolve_ai_config(db, project_id)
    if ai_cfg is None:
        base_prov["degraded_reason"] = "未配置可用 LLM 模型，已降级为知识召回 + 确定性规划"
        return baseline, base_prov

    plan_payload = {
        "instruction": instruction,
        "approved_relations": retrieval.get("relations", [])[:5],
        "follow_up_subject": (request_context or {}).get("subject"),
        "environment": environment,
        "available_scenarios": [
            {"id": sid, "name": sc.name, "risk_level": sc.risk_level}
            for sid, sc in list(pack.scenarios.items())[:15]
        ],
        "available_suites": [
            {"id": sid, "name": su.name, "risk_level": su.risk_level}
            for sid, su in list(pack.suites.items())[:20]
            if "local-mock-only" not in (su.tags or [])
        ],
        "retrieved_knowledge": [
            {"title": it["title"], "source": it["source"], "snippet": it["snippet"][:260]}
            for it in (retrieval.get("items") or [])[:8]
        ],
        "matched_endpoints": list(retrieval.get("matched_endpoints") or ())[:6],
    }

    try:
        resp = ai_client.chat_completions_full(
            db,
            project_id,
            system_prompt=_MISSION_PLAN_SYSTEM_PROMPT,
            user_message=json.dumps(plan_payload, ensure_ascii=False),
            max_tokens=1000,
            temperature=0.1,
            json_mode=True,
        )
        parsed = ai_client.parse_json_object(resp.get("content") or "")
        model_used = str(resp.get("model_name") or getattr(ai_cfg, "model", "") or "")
    except Exception as exc:
        base_prov["degraded_reason"] = f"LLM 规划调用失败（{type(exc).__name__}），已降级为确定性规划"
        return baseline, base_prov

    raw_goals = parsed.get("sub_goals")
    if not isinstance(raw_goals, list) or not raw_goals:
        base_prov["model_used"] = model_used
        base_prov["degraded_reason"] = "LLM 未返回有效子目标，已降级为确定性规划"
        return baseline, base_prov

    targets = list(client_targets or baseline.client_targets or ["desktop_chromium"])
    validated_goals: list[SubGoalSpec] = []
    for idx, rg in enumerate(raw_goals[:3], start=1):
        if not isinstance(rg, dict):
            continue
        mode = str(rg.get("mode") or "react_subgoal").strip()
        target_ref = str(rg.get("target_ref") or "react:focused_probe").strip()
        risk_level: Literal["L0", "L1", "L2"] = "L0"
        if mode == "pack_v2_scenario" and target_ref in pack.scenarios:
            risk_level = pack.scenarios[target_ref].risk_level  # type: ignore[assignment]
        elif mode == "declarative_suite" and target_ref in pack.suites:
            risk_level = pack.suites[target_ref].risk_level  # type: ignore[assignment]
        elif mode != "react_subgoal":
            mode = "react_subgoal"
            target_ref = "react:focused_probe"
        else:
            target_ref = target_ref if target_ref.startswith("react:") else "react:focused_probe"
        # Respect existing safety posture: never silently escalate to L1/L2 if baseline was L0
        if baseline.risk_level == "L0" and risk_level != "L0":
            continue
        validated_goals.append(
            SubGoalSpec(
                sub_goal_id=f"SG-{idx:02d}",
                title=str(rg.get("title") or f"精准核验：{instruction[:50]}")[:160],
                mode=mode,  # type: ignore[arg-type]
                target_ref=target_ref,
                risk_level=risk_level,
                requires_teardown=risk_level in ("L1", "L2"),
                client_targets=targets,
                step_budget=6,
                instruction_excerpt=str(rg.get("instruction_excerpt") or instruction)[:360],
                original_instruction=instruction,
            )
        )

    if not validated_goals:
        base_prov["model_used"] = model_used
        base_prov["degraded_reason"] = "LLM 规划子目标未通过安全校验，已回退确定性规划"
        return baseline, base_prov

    from app.qa_agent.orchestrator import _compute_plan_digest

    baseline.sub_goals = validated_goals
    # Recompute clarify/confirm gate strictly from validated sub-goals
    if all(g.risk_level == "L0" for g in validated_goals) and baseline.state == "CLARIFY":
        remaining_q = [q for q in baseline.clarifications if q.question_id != "confirm_stateful_scope"]
        baseline.clarifications = remaining_q
        if not any(q.blocking and not q.resolved for q in remaining_q):
            baseline.state = "PLAN_FROZEN"
            baseline.risk_level = "L0"
    baseline.plan_digest = _compute_plan_digest(baseline)

    prov = {
        **base_prov,
        "mode": "LLM_KNOWLEDGE_PLAN",
        "model_used": model_used,
        "degraded_reason": "",
        "rationale": str(parsed.get("rationale") or "")[:300],
        "knowledge_hits": hits_brief,
        "matched_endpoints_count": len(retrieval.get("matched_endpoints") or ()),
        "stats": dict(retrieval.get("stats") or {}),
    }
    return baseline, prov
