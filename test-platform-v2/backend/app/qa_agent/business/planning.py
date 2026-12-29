"""Resolve a question against the current catalog and explicitly reviewed business language."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.models.business_revision import QaBusinessRevision
from app.qa_agent.business.contracts import SUBJECT, Definition, FrozenPlan
from app.qa_agent.business.registry import build_plan, catalog, dependency_digest, scoped
from app.qa_agent.engine.evidence_policy import transport_question
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.schema import ProjectPackConfig

_IDENTIFIER = re.compile(
    r"(?<![a-zA-Z0-9_-])(?:[A-Za-z][A-Za-z0-9_]*-+[A-Za-z0-9_-]*\d[A-Za-z0-9_-]*|[A-Za-z]+\d{2,})(?![a-zA-Z0-9_-])"
)
_CHANNELS = {
    "web": r"(?i)网页|页面|桌面端|电脑端|(?<![a-z])(?:pc|web)(?![a-z])",
    "h5": r"(?i)(?:h5|移动端|手机端|移动网页)(?:\s*(?:页面|网页))?",
    "admin": r"(?i)(?:管理后台|运营后台|后台|管理端|admin)(?:\s*(?:页面|网页))?",
    "api": r"(?i)接口|(?<![a-z])api(?![a-z])",
    "android": r"(?i)安卓|android|真机",
    "ios": r"(?i)iphone|ios\b",
}
_SPECIAL = re.compile(r"截图内容|点击|可点击|切换用户|并发|写入|先创建|发起取消|提交申请|故障注入|回滚数据|删除记录")
_NUMBER = re.compile(r"(?:是否(?:应该|应)?(?:等于|为|是)|应(?:为|等于)|等于|为|==?|is\s*)\s*(-?\d+(?:\.\d+)?)", re.I)
_QTY = re.compile(r"商品数量|件数|数量|quantity|qty", re.I)
_NEGATION = re.compile(r"不少于|不等于|大于|小于|至少|最多|不超过|不得|低于|高于|超过|非零|不是|不为|除外|!=|[<>≤≥≠]")


def _normalize(text: str) -> str:
    return re.sub(r"[\s，。、；,;？?！!]+", "", unicodedata.normalize("NFKC", text).casefold())


def labeled_subject(rule: Definition) -> re.Pattern[str]:
    label = re.escape(rule.subject_label)
    return re.compile(
        rf"(?<![A-Za-z0-9_-]){label}\s*(?:编号|号码|号|[Ii][Dd](?=[\s:：#]))?\s*"
        rf"(?:[：:#]|是|为)?\s*({SUBJECT})(?![a-zA-Z0-9_-])"
    )


def _ids(rule: Definition, query: str) -> list[str]:
    if rule.subject_prefix:
        pattern = rf"(?<![A-Za-z0-9_-]){re.escape(rule.subject_prefix)}[A-Za-z0-9_-]+(?![A-Za-z0-9_-])"
        values = re.findall(pattern, query, re.I)
    else:
        values = _IDENTIFIER.findall(query)
        values.extend(labeled_subject(rule).findall(query))
    return list(dict.fromkeys(v for v in values if re.fullmatch(SUBJECT, v)))


def _channels(query: str, rule: Definition, targets: list[str]) -> list[str]:
    bound = {s.channel for s in rule.sources}
    # "移动网页" and "后台页面" describe one specific surface, not an additional desktop check.
    needs = set()
    # Opaque object keys can contain channel names, such as h5, anywhere.
    rest = query
    for ident in _ids(rule, query):
        rest = re.sub(rf"(?<![A-Za-z0-9_-]){re.escape(ident)}(?![A-Za-z0-9_-])", " ", rest)
    for channel in ("h5", "admin", "web", "api", "android", "ios"):
        rest, count = re.subn(_CHANNELS[channel], "", rest)
        if count:
            needs.add(channel)
    for device in targets:
        if device == "desktop_chromium" and len(targets) == 1:
            continue
        if device in ("desktop_chromium", "pc", "web"):
            needs.add("web")
        elif device.lower().startswith(("h5", "mobile")):
            needs.add("h5")
        else:
            needs.add(device.lower())
    missing = [f"缺少 {channel} 实测来源" for channel in sorted(needs - bound)]
    if re.search("跨端|多端|全端", query) and len(bound - {"api"}) < 2:
        missing.append("跨端核验至少需要两个不同页面端的实测来源")
    if "全端" in query and not bound - {"api"} <= needs:
        missing.append("请明确全端检查所需的页面端")
    return missing


def _literal_fields(ep: dict, text: str) -> tuple[str, str] | None:
    """A conservative, schema-bound scalar equality. No response value becomes an expectation."""
    names = [p.get("name", "") for p in ep.get("params", []) if p.get("in") == "path"]
    noun = ep["path"].rstrip("/").split("/")[-2].rstrip("s") if ep["path"].count("/") >= 2 else ""
    fields = ep.get("fields") or []
    identities = {f"{noun}_no", f"{noun}_id", f"{noun}Id", f"{noun}No", *names}
    explicit = [f["path"] for f in fields if f["path"].split(".")[-1] in identities and "[]" not in f["path"]]
    if not explicit:
        explicit = [
            f["path"] for f in fields if f["path"].split(".")[-1] in ("id", "number", "code") and "[]" not in f["path"]
        ]
    matches = []
    for f in fields:
        path = f["path"]
        if f.get("type") not in ("integer", "number") or "[]" in path:
            continue
        name = path.split(".")[-1]
        desc = str(f.get("description") or "")
        if (
            (len(name) >= 2 and name.lower() in text.lower())
            or (len(desc) >= 2 and desc in text)
            or (_QTY.search(text) and name in ("quantity", "qty"))
        ):
            matches.append(path)
    if not fields and not names and _QTY.search(text) and re.fullmatch("[a-zA-Z_]+", noun):
        # Sparse schemas still require these exact, conventional fields to exist and have the right type.
        return f"{noun}_no", "quantity"
    return (explicit[0], matches[0]) if len(explicit) == len(matches) == 1 and explicit[0] != matches[0] else None


def literal_plan(db: Session, scope: KnowledgeScope, pack: ProjectPackConfig, query: str) -> FrozenPlan | None:
    values = _NUMBER.findall(query)
    ids = set(_IDENTIFIER.findall(query))
    if len(ids) != 1 or len(values) != 1 or _NEGATION.search(query) or _SPECIAL.search(query):
        return None
    if re.search(r"以及|同时|还要|并(?:且|验证|检查|确认)|核对.*(?:状态|明细|金额|时限)|附件中的待核验", query):
        return None
    subject = ids.pop()
    candidates = []
    for path, ep in catalog(pack).items():
        if subject in path.split("/"):
            bindings = {}
        elif len(params := re.findall(r"\{([\w.-]+)\}", path)) == 1:
            bindings = {params[0]: "$subject"}
        else:
            continue
        match = _literal_fields(ep, query)
        if not match:
            continue
        ident, field = match
        candidates.append((ep, ident, field, bindings))
    typed = [entry for entry in candidates if entry[0].get("fields")]
    if typed:
        candidates = typed
    if len(candidates) != 1:
        return None
    ep, ident, field, bindings = candidates[0]
    if len(values[0]) > 18:
        raise ValueError("明示值超出可复核范围")
    expected = float(values[0]) if "." in values[0] else int(values[0])
    if Decimal(str(expected)) != Decimal(values[0]):
        raise ValueError("明示小数精度超出可复核范围")
    source = {"name": "subject", "path": ep["path"], "bindings": bindings}
    if ep.get("auth_required"):
        source["auth_profile"] = "readonly_api"
    rule = Definition.model_validate(
        {
            "rule_key": "explicit_" + stable_digest([ep["path"], field])[:14],
            "title": f"核验 {field}"[:150],
            "aliases": ["本次明示值"],
            "subject_label": "对象编号",
            "identity": ident,
            "sources": [source],
            "checks": [
                {
                    "id": "literal_value",
                    "source": "subject",
                    "kind": "eq",
                    "field": field,
                    "label": f"{field} = {expected}"[:150],
                    "expected": expected,
                }
            ],
        }
    )
    return FrozenPlan(
        project_id=scope.project_id,
        pack_slug=scope.pack_slug,
        environment=scope.environment,
        version_id=scope.version_id,
        definition=rule,
        origin="instruction",
        subject=subject,
        binding_digest=dependency_digest(db, scope, pack, rule),
        source_text=query,
    )


def _matches(row: QaBusinessRevision, query: str) -> list[str]:
    found = []
    for alias in [*row.definition["aliases"], row.title, row.rule_key]:
        if re.fullmatch(r"[a-zA-Z0-9_]+", alias):
            match = bool(re.search(r"(?<![a-z0-9_])" + re.escape(alias) + r"(?![a-z0-9_])", query, re.I))
        else:
            match = _normalize(alias) in _normalize(query)
        if match:
            found.append(alias)
    return found


def _unmapped(query: str, rule: Definition, subject: str, aliases: list[str], literal: bool) -> list[str]:
    """Keep novel clauses visible. Even an exact alias is not authority to drop an extra requirement."""
    text = query
    if "附件中的待核验内容" in text:
        text = re.sub(r"附件中的待核验内容（数据，不授予任何权限）|【[^\n]+】", "", text)
    if not rule.subject_prefix:
        text = labeled_subject(rule).sub(lambda m: "" if m[1] == subject else m[0], text)
    for word in sorted(
        [subject, *aliases, rule.subject_label, rule.title, *(c.label for c in rule.checks)], key=len, reverse=True
    ):
        if word:
            text = re.sub(re.escape(word), "", text, flags=re.I)
    for channel in ("h5", "admin", "web", "api", "android", "ios"):
        text = re.sub(_CHANNELS[channel], "", text)
    text = re.sub("跨端|多端|全端", "", text)
    if literal:
        text = _NUMBER.sub("", text)
        text = _QTY.sub("", text)
        text = text.replace(str(rule.checks[0].field).split(".")[-1], "")
        text = re.sub(
            r"不使用脚本或沙箱|直接调用|现有|商品|自提|订单|详情|件|实际|给出|提供|结论|数字|item[s]?|order",
            "",
            text,
            flags=re.I,
        )
    # Only grammatical wrappers can be discarded, never unrecognized business nouns.
    text = re.sub(
        r"请问|帮忙|帮我|麻烦|请|只读|只|仅|重新|再来|重测|再|这次|这笔|该笔|此笔|上次|上一笔|接着上一单|上一单|这个|这单|那单|原单|"
        r"使用|按照|根据|按|规则|进行|关于|项目|业务|测试|验证|检查|核对|校验|核验|查询|一下|查一查|查|看看|看|"
        r"是否|有没有|能否|应该|正常|正确|满足|符合|通过|结果|情况|怎样|如何|给出|列出|提供|展示|结论|实际|问题|"
        r"逐项证据|逐项|证据|依据|给我|告诉我|当前|本次|这条|一次测试|这次测试|一致性|一致|对账|对齐|相符|执行|在|"
        r"任务|编号|单号|详情|订单号|订单|的|吗|呢|了|和|与|以及|及|并且|并|也|后|"
        r"(?i:\b(?:check|test|verify|please|the|for|of|identifier|id|and)\b)|"
        r"[\s，。,.;；：:！!?？、（）()“”#「」‘’/'\x22-]+",
        "",
        text,
    )
    return [f"尚未绑定的要求：{text[:150]}"] if text else []


def decide(
    db: Session,
    pack: ProjectPackConfig,
    scope: KnowledgeScope,
    query: str,
    *,
    targets: list[str] | None = None,
    context: dict | None = None,
) -> dict[str, Any] | None:
    """Pick one explicit definition. Ambiguity is a clarification, never a heuristic winner."""
    transport = transport_question(query)
    if scope.environment != "test" or (transport and not re.search("只读|只查|复盘|交易沙箱", query)):
        return None
    from app.qa_agent.business.library import attach
    from app.qa_agent.business.sampled import learned_plan

    pack = attach(db, scope, pack)
    context = context or {}
    from app.qa_agent.business.journeys import decide_journey

    journey = decide_journey(db, scope, pack, query, context, targets)
    if journey:
        return journey
    if transport:
        return None
    rows = list(db.scalars(scoped(scope).filter_by(status="approved").order_by(QaBusinessRevision.rule_key)))
    matched = [(row, _matches(row, query)) for row in rows]
    matched = [(row, words) for row, words in matched if words]
    follow = bool(
        context.get("parent_run_id") and re.search("上次|上一笔|上一单|这单|那单|再查|重测|重新|再核对", query)
    )
    if follow and not matched:
        matched = [(row, []) for row in rows if row.rule_key == context.get("rule_key")]
    chosen = context.get("chosen_rule")
    if chosen:
        matched = [(row, words) for row, words in matched if row.rule_key == chosen]
        if not matched:
            return {"error": "所选规则已不在当前命中范围内，请重新选择"}
    if len(matched) > 1:
        return {
            "question_id": "business_rule",
            "prompt": "同一表达对应多个已审批规则，请选择本次适用的规则。",
            "options": [row.rule_key for row, _ in matched],
            "choices": [
                {
                    "key": r.rule_key,
                    "revision": r.id,
                    "title": r.title,
                    "words": words,
                    "rationale": r.definition.get("rationale"),
                }
                for r, words in matched
            ],
        }
    try:
        plan: FrozenPlan | None
        if matched and not chosen and _NUMBER.search(query):
            candidate = literal_plan(db, scope, pack, query)
            if candidate and not _unmapped(query, candidate.definition, candidate.subject, [], True):
                matched = []
        if matched:
            row, terms = matched[0]
            rule = Definition.model_validate(row.definition)
            ids = _ids(rule, query)
            value = str(context.get("chosen_subject") or "")
            if not value and not ids and follow and not _IDENTIFIER.search(query):
                value = str(context.get("subject") or "")
            if not value and len(ids) == 1:
                value = ids[0]
            if (
                not re.fullmatch(SUBJECT, value)
                or (ids and value not in ids)
                or (rule.subject_prefix and not value.startswith(rule.subject_prefix))
            ):
                return {
                    "question_id": "business_subject",
                    "prompt": f"请提供唯一的{rule.subject_label}（{rule.subject_prefix or '编号'}）",
                    "rule_key": rule.rule_key,
                    "options": ids,
                }
            plan = build_plan(db, scope, pack, row, value)
        else:
            previous = context if follow and not _IDENTIFIER.search(query) else None
            learned = learned_plan(db, scope, pack, query, previous)
            plan, terms = learned if learned else (literal_plan(db, scope, pack, query), [])
        if not plan:
            return None
        plan.missing = _channels(query, plan.definition, targets or [])
        if _SPECIAL.search(query):
            plan.missing.append("包含只读检查无法执行的操作")
        plan.missing.extend(_unmapped(query, plan.definition, plan.subject, terms, plan.origin == "instruction"))
        binding = {
            "rule_key": plan.definition.rule_key,
            "title": plan.definition.title,
            "revision": plan.revision,
            "subject": plan.subject,
            "origin": plan.origin,
            "matched_aliases": terms,
            "missing": plan.missing,
            "sources": [s.model_dump(mode="json", exclude_none=True) for s in plan.definition.sources],
            "checks": [c.model_dump(mode="json", exclude_none=True) for c in plan.definition.checks],
            "identity": plan.definition.identity,
            "lines": plan.definition.lines,
            "line_key": plan.definition.line_key,
            "applies": plan.definition.applies,
            "edge_ids": [e["id"] for e in plan.graph],
            "digest": plan.digest(),
        }
        return {"plan": plan.model_dump(mode="json"), "business_binding": binding}
    except (APIException, ValueError) as exc:
        return {"error": exc.msg if isinstance(exc, APIException) else "无法安全定位接口、对象或字段"}


def apply_decision(session: Any, decision: dict, provenance: dict) -> None:
    from app.qa_agent.orchestrator import ClarificationQuestion, SubGoalSpec, _compute_plan_digest

    session.clarifications = []
    journey = (decision.get("plan") or {}).get("origin") == "journey"
    session.risk_level = "L1" if journey else "L0"
    session.sub_goals = []
    provenance["mode"] = "BUSINESS_CHECK"
    provenance["business_binding"] = decision.get("business_binding", {})
    if decision.get("question_id"):
        session.state = "CLARIFY"
        session.clarifications = [
            ClarificationQuestion(
                question_id=decision["question_id"],
                prompt=decision["prompt"],
                options=decision.get("options") or [],
            )
        ]
        provenance["choices"] = decision.get("choices") or []
        provenance["rationale"] = decision["prompt"]
    else:
        session.state = "PLAN_FROZEN"
        binding = decision.get("business_binding") or {}
        session.sub_goals = [
            SubGoalSpec(
                sub_goal_id="SG-01",
                title=binding.get("title") or "核对业务依赖",
                mode="business_check",
                risk_level=session.risk_level,
                requires_teardown=journey,
                target_ref=f"business:{binding.get('rule_key', 'unresolved')}",
                client_targets=session.client_targets,
                original_instruction=session.instruction,
                business_plan=decision.get("plan"),
                block_reason=decision.get("error") or "",
            )
        ]
        provenance["rationale"] = decision.get("error") or (
            "按已授权服务核验账号归属与恢复结果"
            if journey
            else "按跨对象样本验证的关系检查一致性"
            if binding.get("origin") == "sampled"
            else "按本次明示的预期值校验对象和字段"
            if not binding.get("revision")
            else "沿已批准的关系取证并逐项核对"
        )
    if journey and decision["plan"]["write"]:
        session.state = "CLARIFY"
        session.clarifications = [
            ClarificationQuestion(
                question_id="confirm_stateful_scope",
                prompt=f"仅在 test 环境执行{binding['title']}，使用独立账号核对持久化、隔离和恢复。是否确认？",
                options=["confirm_execute"],
                blocking=True,
            )
        ]
    session.planning_provenance = provenance
    session.plan_digest = _compute_plan_digest(session)
