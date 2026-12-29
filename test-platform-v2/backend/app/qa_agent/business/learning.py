"""Observations are evidence or review candidates, never a new source of truth."""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.aiqe.services.evidence_redactor import redact_text
from app.core.exceptions import APIException
from app.models.business_revision import QaBusinessRevision as Revision
from app.models.qa_governance import QaKnowledgeFeedbackLog as Signal, QaOrchestrationSessionRecord as Run
from app.qa_agent.business.contracts import Definition, PRIVATE
from app.qa_agent.business.drafting import seconds_in
from app.qa_agent.business.planning import _CHANNELS, _ids, _matches, _NEGATION, _SPECIAL, labeled_subject
from app.qa_agent.business.registry import current, invalid, propose, revision, scoped
from app.qa_agent.business.transactions import write_savepoint
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.pack_loader import stable_digest

_ALIAS = re.compile(
    r"(?:增加别名|新增别名|别名|又称|也叫|俗称|简称|也称|称为|又叫|叫做)\s*[为是:：]?\s*[「“'\"‘]?([\w\-]{2,42})"
)
_NO_ALIAS = re.compile(r"不要|不含|无须|无需|跳过|忽略|取消检查|放行|探活|授权|配置|删除|修改|提交|[0-9]|(?:不|没)符合")


def _safe_term(value: str) -> bool:
    return bool(
        re.fullmatch(r"[\w\-]{2,42}", value)
        and not any(p.search(value) for p in [_SPECIAL, _NEGATION, _NO_ALIAS, PRIVATE])
        and not any(re.search(p, value) for p in _CHANNELS.values())
    )


def run_for_scope(db: Session, scope: KnowledgeScope, run_id: str) -> Run:
    run = db.scalar(
        select(Run).filter_by(
            project_id=scope.project_id,
            pack_slug=scope.pack_slug,
            environment=scope.environment,
            version_id=scope.version_id,
            session_id=run_id,
        )
    )
    if not run:
        invalid("当前范围内未找到任务", 404)
    return run


def _additional_comparison(raw: dict, text: str, check_id: str) -> None:
    """Reuse only the observed side of a reviewed equality. Never replace its existing expectation."""
    clause = text
    for term in sorted([raw["title"], *raw["aliases"]], key=len, reverse=True):
        if clause.startswith((term + "：", term + ":")):
            clause = clause[len(term) + 1 :].strip()
            break
    match = re.fullmatch(r"(.{1,160}?)\s*(?:还应等于|还应与)\s*([a-z][a-z0-9_]*(?:\.[\w-]+)+)\s*(一致)?[。]?", clause)
    if not match or ("还应与" in clause) != bool(match[3]):
        invalid("请写明已有检查名和一个对照字段，例如“库存回补还应等于 order.returned”", 422)
    label, ref = match[1].strip(), match[2]
    checks = raw["checks"]
    matches = [c for c in checks if label in (c["label"], c["id"])]
    if len(matches) != 1 or matches[0]["kind"] != "eq" or (check_id and check_id != matches[0]["id"]):
        invalid("请指明唯一的单值相等检查", 422)
    original = matches[0]
    owner = ref.partition(".")[0]
    if not any(s["name"] == owner and (i == 0 or not s["collection"]) for i, s in enumerate(raw["sources"])):
        invalid("对照字段应来自已关联的单个对象", 422)
    if any(
        c["source"] == original["source"] and c["field"] == original["field"] and c["reference"] == ref for c in checks
    ):
        invalid("规则中已有该对照关系", 422)
    checks.append(
        {
            **original,
            "id": "compare_" + stable_digest([original["id"], ref])[:16],
            "label": f"{label}与{ref}一致",
            "expected": None,
            "reference": ref,
        }
    )


def amend(
    db: Session,
    scope: KnowledgeScope,
    base_id: str,
    text: str,
    *,
    actor: str,
    run_id: str = "",
    origin: str = "correction",
    document_id: str = "",
    alias: str = "",
    check_id: str = "",
) -> Revision:
    base = revision(db, scope, base_id)
    if base.status != "approved":
        invalid("请基于生效中的规则纠错")
    raw = Definition.model_validate(base.definition).model_dump(mode="json")
    text = redact_text(text).strip()[:1500]
    if run_id:
        run = run_for_scope(db, scope, run_id)
        binding = (run.session_json.get("planning_provenance") or {}).get("business_binding") or {}
        if binding.get("rule_key") and binding["rule_key"] != base.rule_key:
            invalid("引用的任务使用了其他规则", 422)
    additional = not alias and ("还应等于" in text or "还应与" in text)
    if additional:
        _additional_comparison(raw, text, check_id)
    added = [alias] if alias else ([] if additional else _ALIAS.findall(text))
    if any(not _safe_term(v) for v in added):
        invalid("无法安全提取别名，请手工核对适用范围", 422)
    raw["aliases"] = list(dict.fromkeys([*raw["aliases"], *added]))
    times = set() if additional else seconds_in(text)
    if times:
        candidates = [c for c in raw["checks"] if c["kind"] == "elapsed_lte" and (not check_id or c["id"] == check_id)]
        explicit = [c for c in candidates if c["id"] in text or c["label"] in text]
        if len(explicit) == 1:
            candidates = explicit
        if len(candidates) != 1:
            invalid("请明确要修改的时限断言", 422)
        target = candidates[0]
        if len(times) > 1:
            if re.search("改为|改成|调整为|取代|替代|收紧|放宽|变为|原为|原来", text):
                times.discard(target["seconds"])
            if len(times) != 1:
                invalid("新时限不唯一，请指明唯一的秒数", 422)
        if re.search("至少|不少于|下限|不得早于|最少|大于|不低于", text):
            invalid("当前时限断言只表示上限，请检查方向", 422)
        target["seconds"] = times.pop()
    if raw == base.definition:
        invalid(
            "未识别出变化。可输入“增加别名 撤单”或“时限改为45秒”或“库存回补还应等于 order.returned”，或编辑规则",
            422,
        )
    if document_id:
        from app.qa_agent.business.registry import resolve
        from app.qa_agent.engine.flywheel import load_effective_knowledge_rules, _norm_title

        documents = load_effective_knowledge_rules(
            db,
            project_id=scope.project_id,
            pack_slug=scope.pack_slug,
            pack=resolve(db, scope),
            version_id=scope.version_id,
            environment=scope.environment,
            include_superseded_references=True,
            max_rules=None,
        )
        names = {d["id"]: _norm_title(d["title"]) for d in documents}
        if document_id not in names:
            invalid("候选依据已不在当前范围")
        retained = [d for d in raw["document_ids"] if names.get(d) != names[document_id]]
        raw["document_ids"] = list(dict.fromkeys([*retained, document_id]))
    try:
        rule = Definition.model_validate(raw)
    except ValueError as exc:
        raise APIException(code=422, msg="候选格式无效，请手工核对规则", http_status=422) from exc
    return propose(
        db,
        scope,
        rule,
        actor=actor,
        parent_id=base.id,
        origin=origin,
        context={
            "run_id": run_id or None,
            "text": text,
            "document_id": document_id or None,
        },
    )


def signals(scope: KnowledgeScope):
    return (
        select(Signal)
        .filter_by(project_id=scope.project_id, version_id=scope.version_id, item_type="observation")
        .where(
            Signal.payload_json["pack_slug"].as_string() == scope.pack_slug,
            Signal.payload_json["environment"].as_string() == scope.environment,
        )
    )


def _record(
    db: Session,
    scope: KnowledgeScope,
    run_id: str,
    kind: str,
    label: str,
    *,
    row: Revision | None = None,
    digest: str = "",
    context: dict | None = None,
) -> dict:
    label = redact_text(label)[:240]
    key = stable_digest(
        [scope.project_id, scope.pack_slug, scope.version_id, scope.environment, row.id if row else None, kind, label]
    )
    # An immutable event per distinct run, grouped by signature in the review queue.
    sid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"aiqe:{key}:{run_id}"))
    if not db.get(Signal, sid):
        db.add(
            Signal(
                id=sid,
                project_id=scope.project_id,
                version_id=scope.version_id,
                session_id=run_id,
                item_type="observation",
                title=label,
                applied_by="aiqe",
                payload_json={
                    "pack_slug": scope.pack_slug,
                    "environment": scope.environment,
                    "kind": kind,
                    "key": key,
                    "review_status": "evidence" if kind in ("verified", "counterexample") else "pending",
                    "revision": row.id if row else None,
                    "rule_key": row.rule_key if row else None,
                    "evidence_digest": digest,
                    **(context or {}),
                },
            )
        )
        db.flush()
    return {"id": sid, "title": label, "kind": kind}


def learn_page_links(db: Session, scope: KnowledgeScope, hints: list[str]) -> list[dict]:
    """Record discovery hints only when a single imported read path explains them."""
    from urllib.parse import urlsplit

    from app.qa_agent.business.registry import catalog, resolve
    from app.qa_agent.engine.evidence_policy import api_target
    from app.qa_agent.risk_policy import normalize_origin

    pack = resolve(db, scope)
    env = pack.environments.get(scope.environment)
    if not env or not env.web_url or not env.api_url:
        return []
    origin = normalize_origin(env.api_url)
    paths = {}
    for endpoint in catalog(pack):
        path = urlsplit(api_target(env.api_url, endpoint)).path
        parts = path.split("/")
        paths[endpoint] = tuple(None if re.fullmatch(r"\{[\w.-]+\}", v) else v for v in parts)
    matches = set()
    for url in hints:
        try:
            if normalize_origin(url) != origin:
                continue
            segments = urlsplit(url).path.split("/")
        except ValueError:
            continue
        candidates = [
            endpoint
            for endpoint, pattern in paths.items()
            if len(pattern) == len(segments)
            and all(
                (bool(actual) if part is None else part == actual)
                for actual, part in zip(segments, pattern, strict=True)
            )
        ]
        if len(candidates) == 1:
            matches.add(candidates[0])

    output = []
    for endpoint in sorted(matches):
        # Keep the route template and a digest only. A concrete request may contain credentials or personal data.
        digest = stable_digest([origin, endpoint, normalize_origin(env.web_url), urlsplit(env.web_url).path])
        output.append(
            _record(
                db,
                scope,
                f"page-{digest[:20]}",
                "page_hint",
                f"Web 入口勘探发现可能关联的只读接口 {endpoint}",
                digest=digest,
                context={"endpoint": endpoint},
            )
        )
    return output


def learn_from_documents(db: Session, scope: KnowledgeScope, items: list[dict], *, actor: str) -> list[dict]:
    """Parse explicit changes only when the document refers to one unambiguous reviewed rule."""
    rows = list(db.scalars(scoped(scope).filter_by(status="approved")))
    result = []
    for item in items if rows else ():
        if not scope.allows(item, bound=True):
            continue
        title = str(item.get("title") or "")
        detail = str(item.get("detail") or "")
        text = detail if title in detail else (title + " " + detail).strip()
        matched = [row for row in rows if _matches(row, text)]
        if len(matched) != 1:
            continue
        row = matched[0]
        doc_id = str(item.get("id") or "")
        if not doc_id:
            continue
        try:
            candidate = amend(db, scope, row.id, text, actor=actor, origin="document", document_id=doc_id)
            result.append({"id": candidate.id, "status": candidate.status, "title": candidate.title})
        except APIException:
            # Unstructured changes are still visible for manual mapping.
            if doc_id not in row.definition.get("document_ids", []):
                result.append(
                    _record(
                        db,
                        scope,
                        "doc:" + stable_digest([doc_id, text]),
                        "document",
                        "相关资料待核对 · " + title,
                        row=row,
                        context={"document_id": doc_id},
                    )
                )
    return result


def _capture_alias(db: Session, scope: KnowledgeScope, run_id: str, query: str) -> dict | None:
    """Consider one short project-specific expression. No numbers, instructions or credentials."""
    if not query or len(query) > 150 or "\n" in query:
        return None
    options = []
    for row in db.scalars(scoped(scope).filter_by(status="approved")):
        rule = Definition.model_validate(row.definition)
        # Without a stable prefix, require an explicit object label in this
        # question. Never attribute a bare number to the only project rule.
        ids = _ids(rule, query)
        if not rule.subject_prefix and (not ids or labeled_subject(rule).findall(query) != ids):
            continue
        if len(ids) == 1:
            options.append((row, rule, ids[0]))
    if len(options) != 1:
        return None
    row, rule, subject = options[0]
    term = query.replace(subject, "").replace(rule.subject_label, "")
    if not rule.subject_prefix:
        term = labeled_subject(rule).sub("", query)
    term = re.sub(
        r"^(?:[\s，,：:]+|请问|帮我|请|只读|测试|核验|查看|验证|检查|核对|查一下|查|看看|看|一下|这单|的)+", "", term
    )
    term = re.sub(r"(?:[\s，,?。？!！]+|了吗|吗|呢|是否正常|是否正确|是否符合规则)+$", "", term)
    if not _safe_term(term) or _matches(row, query) or re.search("同时|另外|顺便|附带|还要|以及|并且|额外", term):
        return None
    if not re.search(r"[\u4e00-\u9fff]", term):
        return None
    try:
        cand = amend(db, scope, row.id, term, actor="aiqe", run_id=run_id, origin="expression", alias=term)
    except APIException:
        return None
    if cand.status == "pending":
        return {"id": cand.id, "kind": "expression", "title": f"待审别名 · {term}", "status": cand.status}
    return None


def _observe(db: Session, scope: KnowledgeScope, session: Any, report: dict) -> list[dict]:
    run_id = report["run_id"]
    binding = (session.planning_provenance or {}).get("business_binding") or {}
    row = current(db, scope, binding["rule_key"]) if binding.get("revision") else None
    events: list[dict] = []
    if row and row.id != binding["revision"]:
        return events
    for part in report["sub_goal_results"]:
        evidence = part.get("evidence") or {}
        result = evidence.get("business_result") or {}
        if binding.get("origin") == "journey" and result:
            from app.qa_agent.business.journeys import record

            events.extend(record(db, scope, run_id, binding, result))
        if binding.get("origin") == "sampled" and result:
            from app.qa_agent.business.sampled import reinforce

            events.extend(reinforce(db, scope, run_id, binding, result))
        if row and result and result.get("revision") == row.id:
            digest = result.get("evidence_digest") or ""
            if result.get("outcome") == "PASS":
                events.append(_record(db, scope, run_id, "verified", "已复核 · " + row.title, row=row, digest=digest))
            # A failed source blocks every dependent assertion with the same reason.
            # Keep the per-assertion report but record the root cause only once.
            blocked_sources = {
                c["reason"]
                for c in result.get("checks", [])
                if c["status"] == "BLOCKED" and c["id"].startswith("source-") and c.get("reason")
            }
            for check in result.get("checks", []):
                if check["status"] == "PASS":
                    continue
                label = check.get("label") or check["id"]
                detail = (result.get("diagnostics") or {}).get(check["id"]) if check["status"] == "BLOCKED" else None
                reason = detail or check.get("reason")
                if check["status"] == "BLOCKED" and reason in blocked_sources and not check["id"].startswith("source-"):
                    continue
                kind = "counterexample" if check["status"] == "FAIL" else "drift"
                events.append(
                    _record(
                        db,
                        scope,
                        run_id,
                        kind,
                        f"{label} · {reason or '预期与实测不符'}",
                        row=row,
                        digest=digest,
                        context={"check_id": check["id"]},
                    )
                )
        elif row and not result and part["outcome"] == "BLOCKED":
            events.append(_record(db, scope, run_id, "gap", part["reason"], row=row))
        for text in (evidence.get("summary") or {}).get("learning_suggestions") or []:
            if isinstance(text, str) and not PRIVATE.search(text):
                events.append(_record(db, scope, run_id, "model", text, row=row))
    # A bound rule with an unmapped clause has an additional obligation. Treat
    # that gap as evidence for review, never as a synonym for the existing rule.
    if report["release_verdict"] == "NEEDS_INFO" and not binding:
        cand = _capture_alias(db, scope, run_id, session.instruction)
        if cand:
            events.append(cand)
    return events


def observe(db: Session, project_id: int, version_id: str | None, session: Any, report: dict) -> list[dict]:
    """Isolate optional learning from the test verdict, including DB failures."""
    try:
        with write_savepoint(db):
            return _observe(
                db, KnowledgeScope(project_id, report["pack_slug"], version_id, session.environment), session, report
            )
    except Exception as exc:
        logging.getLogger(__name__).warning("Cannot record observations: %s", type(exc).__name__)
        return [{"kind": "error", "title": "学习记录写入失败，测试证据不受影响"}]
