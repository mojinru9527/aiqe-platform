"""Build editable drafts from project contracts. No generated rule is active until review."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from app.qa_agent.business import model_hints
from app.qa_agent.business.catalog_fields import (
    _fields,
    _join_ref,
    _key,
    _key_field,
    _match,
    _parameter_names,
    _scalar_fields,
    _single,
    _subject_fields,
    upstream_index,
    upstream_path,
)
from app.qa_agent.business.registry import catalog, invalid, resolve
from app.qa_agent.engine.flywheel import load_effective_knowledge_rules
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.pack_loader import stable_digest

_TIME = re.compile(r"(\d{1,8})\s*(秒|分钟|小时|seconds?|minutes?|hours?)", re.I)
_PER_LINE = re.compile(r"逐行|每一?行|逐条明细|每一?(?:条|项)明细|按行核对|(?:each|per)\s+line\b", re.I)
_ONCE = re.compile(r"仅一|一次|一笔|唯一|恰好一|只能一|exactly once|only once", re.I)


def seconds_in(text: str) -> set[int]:
    results = set()
    for number, unit in _TIME.findall(text):
        scale = (
            3600
            if unit.lower().startswith(("小时", "hour"))
            else 60
            if unit.lower().startswith(("分钟", "minute"))
            else 1
        )
        results.add(int(number) * scale)
    return results


def _line_schema(op: dict, text: str) -> tuple[str | None, str | None, dict]:
    if not _PER_LINE.search(text):
        return None, None, {}
    rows, fields, _ = _fields(op)
    if not rows or _subject_fields(op)[2]:
        return None, None, {}
    key = _single(
        [
            k
            for k, f in fields.items()
            if f.get("type") in ("string", "integer")
            and re.fullmatch(r"(?:line|row|detail|item)(?:id|no|number|key|ref|code)", _key(k))
        ]
    )
    return rows, key, fields if key else {}


def _timestamp(fields: dict) -> str | None:
    return _single([k for k, f in fields.items() if f.get("format") == "date-time" or k.endswith(("_at", "At"))])


def _amounts(fields: dict) -> list[str]:
    return [k for k, f in fields.items() if f.get("type") in ("integer", "number") and not _key_field(k)]


def _measure_link(text: str, key: str, fields: dict[str, dict], subject: dict[str, dict]) -> str | None:
    """A matching name or a stated equality is evidence. Being the only number is not."""

    def terms(name, schema):
        desc = str(schema[name].get("description") or "").strip()
        if 1 < len(desc) <= 50 and sum(f.get("description") == desc for f in schema.values()) == 1:
            return [name, desc]
        return [name]

    def stated(left, right):
        relation = (
            r"\s*(?:的)?(?:合计|总和|总额|之和)?\s*(?:应当|需要|必须|应|要|需|须)?"
            r"\s*(?:等于|==|=|与之相等|equals?)\s*(?:原)?"
        )
        return re.search(
            r"(?<![a-zA-Z0-9_])" + re.escape(left) + relation + re.escape(right) + r"(?![a-zA-Z0-9_])", text, re.I
        )

    labels = terms(key, fields)
    candidates = []
    for name in _amounts(subject):
        other = terms(name, subject)
        if (
            _key(name) == _key(key)
            or set(labels) & set(other)
            or any(stated(a, b) or stated(b, a) for a in labels for b in other)
        ):
            candidates.append(name)
    return _single(candidates)


def _predicates(text: str, fields: dict, *, context: str) -> tuple[dict, dict]:
    """Bind only unambiguous, explicit field/value clauses, never sampled response values."""
    conditions: dict[str, Any] = {}
    equalities: dict[str, Any] = {}
    for name, meta in fields.items():
        if meta.get("type") not in ("string", "boolean", "number", "integer") or _key_field(name):
            continue
        names = [name]
        desc = str(meta.get("description") or "")
        if 1 < len(desc) < 50 and sum(f.get("description") == desc for f in fields.values()) == 1:
            names.append(desc)
        names_re = "|".join(re.escape(v) for v in names)
        matches = []
        for clause in re.split(r"[，。；,;\n]", text):
            for m in re.finditer(
                rf"(?<![a-zA-Z0-9_])(?:{names_re})\s*(?:应为|为|必须为|等于|==|=|是)\s*"
                r"['“\x22]?([A-Za-z0-9_\-]+)['”\x22]?(?![a-zA-Z0-9_])",
                clause,
            ):
                value: Any = m[1]
                if meta["type"] == "boolean":
                    if value not in ("true", "false"):
                        continue
                    value = value == "true"
                if meta["type"] in ("integer", "number"):
                    if not re.fullmatch(r"-?\d{1,12}", value) or clause[m.end() :].startswith("."):
                        continue
                    value = int(value)
                condition = (context == "main" and re.search("前提|适用|条件|仅在|只对|仅对|当.*时", clause)) or (
                    context == "collection" and re.search("只统计|仅统计|仅计|筛选|只计|过滤条件|限定", clause)
                )
                matches.append((bool(condition), value))
        if len(set(matches)) == 1:
            predicate, value = matches[0]
            (conditions if predicate else equalities)[name] = value
    return conditions, equalities


def check_label(key: str, fields: dict) -> str:
    """Prefer a short, unambiguous caption. The actual path remains in the assertion."""
    desc = str((fields.get(key) or {}).get("description") or "").strip()
    if re.fullmatch(r"[\u4e00-\u9fff]{2,20}", desc) and sum(f.get("description") == desc for f in fields.values()) == 1:
        return f"核对{desc}"
    return f"核对 {key}"[:160]


def _add_equalities(checks: list, source: str, expected: dict, many: bool, fields: dict) -> None:
    for key, val in expected.items():
        checks.append(
            {
                "id": f"value_{len(checks)}",
                "label": check_label(key, fields),
                "kind": "all_eq" if many else "eq",
                "source": source,
                "field": key,
                "expected": val,
            }
        )


def _build(
    apis: dict,
    root: str,
    text: str,
    title: str,
    aliases: list[str],
    label: str,
    prefix: str,
    documents: list[str],
    *,
    hints: dict | None = None,
) -> tuple[dict, list[str]]:
    if root not in apis:
        invalid("选择一个已导入的只读详情接口", 422)
    op = apis[root]
    rows, subject_fields, many = _subject_fields(op)
    nested = sorted(
        {f["path"] for f in op.get("fields") or [] if f.get("type") == "array" and f["path"].count("[]") == 1}
    )
    choice = _single(
        [name for name in nested if re.search(rf"(?<![a-zA-Z0-9_.]){re.escape(name)}(?![a-zA-Z0-9_])", text)]
    )
    if choice:
        rows, subject_fields, many = choice, _scalar_fields(op, choice + "[]."), True
    subject_fields = {
        name: meta
        for name, meta in subject_fields.items()
        if _key(name.split(".")[-1]) not in {"traceid", "requestid", "correlationid", "spanid"}
    }
    lines, line_key, detail = _line_schema(apis[root], text)
    per_line = bool(_PER_LINE.search(text))
    root_params = _parameter_names(op)
    required = [
        name
        for name in root_params
        if _key(name)
        not in {
            "day",
            "date",
            "startdate",
            "enddate",
            "page",
            "pageno",
            "pagesize",
            "pagenumber",
            "offset",
            "limit",
            "cursor",
            "traceid",
            "requestid",
            "correlationid",
            "spanid",
        }
    ]
    identity = _match(required[0], subject_fields) if len(required) == 1 else None
    identity = (
        identity
        or ("id" if choice and "id" in subject_fields else None)
        or _single([k for k in subject_fields if _key_field(k)])
        or ""
    )
    entry: dict[str, Any] = {
        "name": "main",
        "path": root,
        "bindings": {name: "$subject" for name in required},
        "rows": rows,
        "collection": many,
    }
    if apis[root].get("auth_required"):
        entry["auth_profile"] = "readonly_api"
    sources = [entry]
    checks: list[dict] = []
    notes = []
    if omitted := [key for key in root_params if key not in required]:
        notes.append("请配置固定查询参数或分页，不能用对象编号替代 " + "、".join(omitted))
    if nested and not choice and not identity:
        notes.append("请明确选择分组内的对象集合，例如 " + "、".join(nested[:4]))
    applies, expected = _predicates(text, subject_fields, context="main")
    if per_line and not line_key:
        notes.append("需求要求逐行核对，未唯一识别明细集合和行号。请补充后逐项配置，不能用总数代替")
    else:
        _add_equalities(checks, "main", expected, many, subject_fields)
        if line_key:
            _, line_values = _predicates(text, detail, context="related")
            _add_equalities(checks, "line", line_values, False, detail)
    if not identity:
        notes.append("请确认详情响应中的对象编号字段")
    threshold = _single(sorted(seconds_in(text)))
    start = _timestamp(subject_fields)
    index = {} if per_line or many else upstream_index(apis, root, subject_fields, identity)
    prose = "\n".join(line for line in text.splitlines() if not re.match(r"^(GET|POST|PUT|PATCH|DELETE) /", line))

    # Process reachable operations first so a directly tested lookup can be reused.
    def deferred(path: str) -> bool:
        return any(not _match(k, subject_fields) for k in _parameter_names(apis[path]))

    for path in sorted(apis, key=deferred) if index else apis:
        ep = apis[path]
        if path == root or (per_line and not line_key):
            continue
        rows, fields, many = _fields(ep)

        def link(key, path=path):
            return _join_ref(key, subject_fields, detail, (hints or {}).get((path, key)))

        params = {key: link(key) for key in _parameter_names(ep)}
        unresolved = [key for key, ref in params.items() if not ref]
        joins = {
            key: ref
            for key in fields
            if (ref := link(key)) and (_key_field(ref.partition(".")[2]) or ref == "main." + identity)
        }
        if line_key and not {"main." + identity, "line." + line_key} <= set(joins.values()):
            notes.append(f"{path} 未同时证明主对象和明细行号，未自动关联")
            continue
        extra = None
        message = ""
        if unresolved:
            key = unresolved[0]
            via = upstream_path(index, identity, subject_fields, ep, fields, key) if len(unresolved) == 1 else None
            if via:
                lookup = next((s for s in sources if s["path"] == via["path"]), None)
                if lookup is None:
                    lookup = extra = {**via, "name": f"related_{len(sources)}"}
                params[key] = joins[key] = lookup["name"] + "." + key
                message = f"{path} 需要 {key}，建议先用 {identity} 查 {via['path']} 并回查归属，请复核关联"
            elif not per_line and any(
                re.search(r"(?<![a-zA-Z0-9_])" + re.escape(k) + r"(?![a-zA-Z0-9_])", prose, re.I) for k in unresolved
            ):
                # Keep explicit but ambiguous dependencies visibly unbound. They
                # are editable and intentionally fail Definition validation.
                for missing_key in unresolved:
                    params[missing_key] = ""
                    if missing_key in fields:
                        joins[missing_key] = ""
                message = f"{path} 无法唯一验证 {'、'.join(unresolved)} 的上游来源，请先补充请求参数及关联键"
            else:
                continue
        if not joins and not message:
            continue
        if extra and len(sources) > 10:
            notes.append("新增中间来源将超过 12 个来源上限，请拆分检查")
            continue
        alias = f"related_{len(sources) + int(extra is not None)}"
        src: dict[str, Any] = {
            "name": alias,
            "path": path,
            "rows": rows,
            "collection": many,
            "bindings": params,
            "joins": joins,
        }
        if ep.get("auth_required"):
            src["auth_profile"] = "readonly_api"
        filters, expected = _predicates(text, fields, context="collection" if many else "related")
        src["filters"] = filters
        _add_equalities(checks, alias, expected, many, fields)
        if many:
            outer = [f["path"] for f in ep.get("fields", []) if "[]" not in f["path"]]
            next_key = _single([k for k in outer if _key(k) in ("nextcursor", "nextpagetoken")])
            param = _single(
                [
                    p["name"]
                    for p in ep.get("params", [])
                    if p.get("in") == "query" and _key(p["name"]) in ("cursor", "pagetoken")
                ]
            )
            if next_key and param:
                src.update(next_cursor=next_key, cursor_param=param)
            src["total"] = _single([k for k in outer if _key(k) in ("total", "totalcount")])
            src["event_id"] = _single([k for k in fields if k not in joins and _key(k) in ("id", "eventid", "entryid")])
            src["watermark"] = _single(
                [f["path"] for f in ep.get("fields", []) if _key(f["path"]) in ("asof", "watermark", "completethrough")]
            )
            if not src["watermark"]:
                notes.append(f"{path} 请确认集合完整性或配置分页和水位")
            if _ONCE.search(text):
                checks.append(
                    {
                        "id": alias + "_once",
                        "label": "核对唯一事件",
                        "kind": "event_count",
                        "source": alias,
                        "expected": 1,
                    }
                )
        for key in _amounts(fields):
            other = _measure_link(text, key, fields, detail if line_key else subject_fields)
            if not other and key not in expected and key not in filters:
                owner = "明细" if line_key else "主对象"
                notes.append(f"{path} 未说明 {key} 与{owner}哪个数值相等，未自动比较")
            if other:
                checks.append(
                    {
                        "id": f"comparison_{len(checks)}",
                        "label": check_label(key, fields),
                        "source": alias,
                        "field": key,
                        "kind": "sum" if many else "eq",
                        "reference": ("line." if line_key else "main.") + other,
                    }
                )
        when = _timestamp(fields)
        if threshold is not None and start and when:
            checks.append(
                {
                    "id": alias + "_elapsed",
                    "label": "核对完成时限",
                    "kind": "elapsed_lte",
                    "source": alias,
                    "field": when,
                    "reference": "main." + start,
                    "seconds": threshold,
                }
            )
        if any(c["source"] == alias for c in checks):
            if extra:
                sources.append(extra)
            if message:
                notes.append(message)
            sources.append(src)
        if len(sources) == 12:
            notes.append("已达到 12 个来源上限，请拆分其他业务关系")
            break
    if not checks:
        notes.append("无法从资料中确定预期，请添加断言。系统不会把观察值当作预期")
    if len(sources) == 1:
        notes.append("未唯一识别其他关联来源，可手动选择接口和关联键")
    return {
        "rule_key": "rule_" + stable_digest([root, title])[:12],
        "title": title,
        "aliases": aliases,
        "subject_label": label,
        "subject_prefix": prefix,
        "identity": identity,
        **({"lines": lines, "line_key": line_key} if lines else {}),
        "applies": applies,
        "sources": sources,
        "checks": checks,
        "document_ids": documents,
        "rationale": text[:1500],
    }, notes


def suggest(
    db: Session,
    scope: KnowledgeScope,
    *,
    root: str,
    title: str,
    aliases: list[str],
    label: str,
    prefix: str,
    text: str,
    document_ids: list[str],
    use_model: bool,
) -> dict:
    from app.aiqe.services.evidence_redactor import redact_text

    pack = resolve(db, scope)
    apis = catalog(pack)
    available = load_effective_knowledge_rules(
        db,
        project_id=scope.project_id,
        pack_slug=pack.slug,
        version_id=scope.version_id,
        environment=scope.environment,
        pack=pack,
        max_rules=None,
    )
    selected = [r for r in available if r["id"] in document_ids and r.get("authority") != "lead"]
    if set(document_ids) != {r["id"] for r in selected}:
        invalid("请选择当前范围可用的需求条目", 422)
    text = redact_text("\n".join([text, *(r["detail"] for r in selected)]).strip())
    if len(text) > 6000:
        invalid("一次最多使用 6,000 字符的需求，请按业务拆分", 422)
    draft, notes = _build(apis, root, text, title, aliases, label, prefix, document_ids)
    mode = "catalog"
    if use_model:
        from app.services import ai_client
        from app.qa_agent.engine.llm_brain import _safe_resolve_ai_config

        message, context = model_hints.context(apis, root, text, draft)
        if not _safe_resolve_ai_config(db, scope.project_id):
            notes.append("未配置可用模型，已按契约匹配")
        elif len(message) > 24000:
            notes.append("契约超过模型输入预算，已用完整契约做字段匹配")
        else:
            try:
                resp = ai_client.chat_completions_full(
                    db,
                    scope.project_id,
                    system_prompt=model_hints.PROMPT if context["candidates"] else model_hints.TERM_PROMPT,
                    user_message=message,
                    max_tokens=560,
                    temperature=0.0,
                    json_mode=True,
                )
                proposed = ai_client.parse_json_object(resp.get("content") or "")
                terms, hints = model_hints.validated_hints(proposed, context)
                updated, pending = _build(
                    apis, root, text, title, [*aliases, *terms][:40], label, prefix, document_ids, hints=hints
                )
                if updated != draft:
                    draft = model_hints.preserve_obligations(draft, updated)
                    mode = "model"
                    notes = [*pending, "模型仅补充需求原词与契约中的关联键，请复核后提交"]
                    notes.extend("建议叫法 · " + term for term in terms if term in draft["aliases"])
                    for (path, field), other in hints.items():
                        if any(s["path"] == path for s in draft["sources"]):
                            notes.append(f"建议关联 · {path} 的 {field} 对应主对象 {other}")
                else:
                    notes.append("模型未补充可验证的叫法或关联，保留契约草案")
            except Exception as exc:
                notes.append(f"模型未给出有效的受限结构（{type(exc).__name__}），已保留契约草案")
    return {"draft": draft, "notes": notes, "mode": mode}
