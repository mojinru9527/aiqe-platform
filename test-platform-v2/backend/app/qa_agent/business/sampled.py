"""Explicit consistency requests can use learned evidence without changing release rules."""

from __future__ import annotations

import re
from typing import Any

from app.qa_agent.business.contracts import Definition, FrozenPlan
from app.qa_agent.business.library import lookup
from app.qa_agent.business.registry import dependency_digest, invalid
from app.qa_agent.pack_loader import stable_digest


def _unproven(row, query: str) -> None:
    """Use the whole project as a diagnostic index, without granting new target access."""
    hits = []
    for doc in row.documents:
        for ref in doc.get("references", []):
            leaf = ref["path"].split("/")[-1]
            exact = ref["path"] in query and re.search(
                r"(?<![a-zA-Z0-9_/.-])" + re.escape(ref["path"]) + r"(?![a-zA-Z0-9_/-])", query
            )
            if exact or (
                len(leaf) >= 5
                and leaf in query
                and re.search(r"(?<![a-zA-Z0-9_/-])" + re.escape(leaf) + r"(?![a-zA-Z0-9_/-])", query)
            ):
                source = "客户端引用" if ref["source"] == "client" else "请求观测"
                invalid(f"{ref['service']} 仅有{source}，缺少正式契约和归属证据，不能判定一致")
        for ep in doc["operations"]:
            title = ep["summary"]
            path = ep["path"]
            by_path = len(path) >= 4 and path in query and re.search(re.escape(path) + r"(?![a-zA-Z0-9_/-])", query)
            by_title = (
                2 <= len(title) <= 50
                and title in query
                and re.search(r"(?<![a-zA-Z0-9_/-])" + re.escape(title) + r"(?![a-zA-Z0-9_/-])", query)
            )
            if not (by_path or by_title):
                continue
            details = []
            for hint in ep.get("candidate_inputs", [])[:2]:
                meaning = "含义有歧义" if hint["ambiguous"] else hint["meaning"]
                details.append(f"{hint['parameter']} {meaning} 有 {hint['count']} 个候选来源")
            score = (bool(by_path), len(path if by_path else title), bool(details))
            hits.append((score, f"{doc['name']} · {ep['method']} {path} " + "，".join(details)))
    if hits:
        ranked = sorted(hits, reverse=True)
        invalid("已收录契约 " + "、".join(text for _, text in ranked[:3]) + "，缺少实测归属证据，不能判定一致")
    invalid("尚未找到已采样的跨接口关系，请先选择已授权的公开查询")


def learned_plan(db, scope, pack, query: str, previous: dict | None = None) -> tuple[FrozenPlan, list[str]] | None:
    from app.qa_agent.business.planning import labeled_subject

    if not re.search("一致|对照|相符|对齐|相同|有无差异|有没有差异", query):
        return None
    row = lookup(db, scope)
    if not row:
        return None
    titles = sorted({link["title"] for link in row.links}, key=len, reverse=True)
    matched = set(re.findall("|".join(map(re.escape, titles)), query)) if titles else set()
    links = [link for link in row.links if link["title"] in matched]
    if not links and previous and str(previous.get("rule_key", "")).startswith("observed_"):
        prior = next((link for link in row.links if link["id"] == previous["rule_key"]), None)
        if not prior or not previous.get("subject"):
            invalid("上次采样关系已撤销或缺少对象，请重新指定")
        # Only the scoped subject is carried forward. Rebuild checks from live evidence.
        expanded = f"{prior['title']}编号 {previous['subject']} {query}"
        return learned_plan(db, scope, pack, expanded)
    if not links:
        if "跨接口" in query:
            _unproven(row, query)
        return None
    if len({(e["root"], e["rows"], e["identity"], e["title"]) for e in links}) != 1:
        invalid("匹配到多个集合，请指定唯一业务对象和来源")
    if any(e.get("suspended") for e in links):
        invalid("复采未能印证原有检查，已暂停该组核对，请检查契约和数据")
    if len(links) > 10:
        invalid("关联数量超出本次检查范围，请缩小采样范围")
    first = links[0]
    title = first["title"]
    base = Definition.model_validate(first["definition"])
    ids = labeled_subject(base).findall(query)
    if len(ids) != 1:
        invalid(f"请提供一个{title}编号")
    sources = [base.sources[0]]
    checks = []
    graph = []
    for idx, link in enumerate(links):
        rule = Definition.model_validate(link["definition"])
        if dependency_digest(db, scope, pack, rule) != link["digest"]:
            invalid("采样依赖已变化，请重新学习")
        alias = f"lookup_{idx}"
        sources.append(rule.sources[1].model_copy(update={"name": alias}))
        count = link["active"]
        for j, check in enumerate(rule.checks[:count]):
            checks.append(check.model_copy(update={"id": f"match_{idx}_{j}", "source": alias}))
        graph.append({"id": link["id"], "source": alias, "pending": link["fields"][count:], "digest": link["digest"]})
    combined = Definition.model_validate({**base.model_dump(), "checks": checks, "sources": sources})
    plan = FrozenPlan(
        project_id=scope.project_id,
        pack_slug=scope.pack_slug,
        version_id=scope.version_id,
        environment=scope.environment,
        subject=ids[0],
        definition=combined,
        origin="sampled",
        graph=graph,
        binding_digest=dependency_digest(db, scope, pack, combined),
        source_text=query,
    )
    labels = {link["role"] for link in links if link.get("role") and link["role"] not in title}
    common = set.intersection(
        *[{p["field"].replace("_", "").casefold() for p in link["fields"][: link["active"]]} for link in links]
    )
    aliases = {
        "name": "名称",
        "nameen": "英文名",
        "status": "状态",
        "title": "标题",
        "category": "分类",
        "code": "编码",
    }
    labels.update(aliases[k] for k in common if k in aliases)
    terms = [title, "跨接口", "对照", "列表", "相同", "有无差异", "有没有差异", *sorted(labels)]
    return plan, list(dict.fromkeys(word for word in terms if word in query))


def corroborate(plan: FrozenPlan, snapshots: dict, checks: list) -> dict:
    """Compare pending fields on this exact capture. Return metadata only, never unprojected values."""
    packets = {p["name"]: p["rows"] for p in snapshots.values()}
    main = plan.definition.sources[0]
    roots = [r for r in packets.get(main.name, []) if str(r.get(plan.definition.identity)) == plan.subject]
    if len(roots) != 1 or checks[0]["status"] != "PASS":
        return {}
    result = {}
    for edge in plan.graph:
        alias = edge["source"]
        rows = packets.get(alias, [])
        if len(rows) != 1 or not any(c.get("source") == alias and c["status"] == "PASS" for c in checks):
            continue
        pending = edge["pending"]
        matches = []
        for pair in pending:
            left = roots[0].get(pair["reference"].partition(".")[2])
            right = rows[0].get(pair["field"])
            matches.append(
                type(left) in (int, str) and type(left) is type(right) and str(left).strip() != "" and left == right
            )
        src = next(s for s in plan.definition.sources if s.name == alias)
        owner = rows[0].get(next(iter(src.joins)))
        result[edge["id"]] = {"owner": stable_digest(str(owner)), "agreement": all(matches) if matches else None}
    return result


def reinforce(db, scope, run_id: str, binding: dict, result: dict) -> list[dict[str, Any]]:
    from sqlalchemy import select
    from app.models.qa_governance import QaKnowledgeFeedbackLog as Signal
    from app.qa_agent.business.learning import _record

    row = lookup(db, scope)
    if not row or result.get("plan_digest") != binding.get("digest"):
        return []
    seen = {
        (payload or {}).get("relation")
        for payload in db.scalars(
            select(Signal.payload_json).filter_by(
                project_id=scope.project_id, session_id=run_id, item_type="observation"
            )
        )
    }
    statuses = {c["id"]: c["status"] for c in result["checks"]}
    subject = stable_digest(binding["subject"])
    changes = []
    updated = []
    for original in row.links:
        link = dict(original)
        updated.append(link)
        if link["id"] in seen or link["id"] not in binding["edge_ids"] or link.get("suspended"):
            continue
        index = binding["edge_ids"].index(link["id"])
        expected = [c["id"] for c in binding["checks"] if c.get("source") == f"lookup_{index}"]
        outcomes = [statuses.get(cid, "BLOCKED") for cid in expected]
        if "FAIL" in outcomes:
            kind = "counterexample"
            link["conflicts"] += 1
            text = "跨来源值不一致，保留原检查"
        elif not outcomes or any(s != "PASS" for s in outcomes):
            kind = "drift"
            link["blocked"] += 1
            text = "归属或字段证据不足"
        else:
            kind = "verified"
            link["verified_runs"] += 1
            text = "重新核对通过"
            trial = result.get("corroborated", {}).get(link["id"]) or {}
            owner = trial.get("owner")
            owners = link.get("owners", [])
            if owner and owner not in owners and subject not in link["subjects"] and len(link["subjects"]) < 500:
                link["owners"] = [*owners, owner]
                link["subjects"] = [*link["subjects"], subject]
                link["support"] += 1
                if trial.get("agreement") is True and not link.get("disputed"):
                    link["active"] = len(link["fields"])
                    text = "新对象验证了附加关系，后续检查将包含 " + "、".join(p["field"] for p in link["fields"][1:])
            if trial.get("agreement") is False:
                link["disputed"] = True
                text = "附加关系存在冲突或缺证，暂停扩展"
                kind = "drift"
        changes.append(
            _record(
                db,
                scope,
                run_id,
                kind,
                link["title"] + " · " + link["foreign"] + " · " + text,
                digest=result.get("evidence_digest", ""),
                context={"relation": link["id"]},
            )
        )
    row.links = updated
    db.flush()
    return changes
