"""Version-scoped service catalog. Importing documentation never calls a target."""

from __future__ import annotations

import json
import re
from collections import Counter

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.aiqe.services.evidence_redactor import redact_text
from app.core.exceptions import APIException
from app.models.business_revision import QaContractLibrary
from app.qa_agent.business.contracts import PRIVATE
from app.qa_agent.business.registry import invalid
from app.qa_agent.business.semantics import enrich
from app.qa_agent.engine.knowledge_scope import KnowledgeScope, assert_version
from app.qa_agent.intake import MAX_ITEMS, _endpoints, _fields, _ref
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.schema import ProjectPackConfig
from app.services.audit_service import write_audit

_UNSAFE = re.compile(
    r"admin|actuator|internal|secret|token|auth|login|logout|captcha|password|sms|/test|"
    r"refresh|reset|push|sync|initial|/init|rehandle|send|delete|remove|update|save|create|trigger|"
    r"start|stop|close|fix|clear|expire|callback|charge|purchase|cancel|toggle|block|subscribe|"
    r"/(?:sign|setting|my_|redis|cache|hm?get|zm?ulti|getKey|stream|v_stream|v_origin_stream)|"
    r"同步|发送|推送|更新|删除|初始化|修改|登录|设置|上传|重置|触发|创建|取消",
    re.I,
)


def lookup(db: Session, scope: KnowledgeScope) -> QaContractLibrary | None:
    return db.get(QaContractLibrary, stable_digest(vars(scope)))


def persist(db: Session) -> None:
    try:
        db.flush()
    except (StaleDataError, IntegrityError) as exc:
        raise APIException(code=409, msg="项目知识已并发更新，请刷新后重试", http_status=409) from exc


def _body(doc: dict, operation: dict) -> list:
    content = _ref(doc, operation.get("requestBody")).get("content", {})
    schemas = [info.get("schema") for mime, info in content.items() if "json" in mime or "form" in mime]
    schemas.extend(
        _ref(doc, p).get("schema") for p in operation.get("parameters", []) if _ref(doc, p).get("in") == "body"
    )
    result: dict[str, dict] = {}
    for schema in schemas:
        for field in _fields(doc, schema):
            if not PRIVATE.search(field["path"]):
                result[field["path"]] = field
            if len(result) > MAX_ITEMS:
                invalid("请求结构超出字段上限", 422)
    return list(result.values())


def _fields_safe(fields: list) -> list:
    return [
        {**f, "description": redact_text(f.get("description", ""))[:240]}
        for f in fields
        if not PRIVATE.search(f.get("path", f.get("name", "")))
    ]


def _references(name: str, items: list) -> dict:
    """Keep client references and observed requests distinct from declared operations."""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        invalid("引用清单为空或超出上限", 422)
    refs = []
    for item in items:
        if (
            not isinstance(item, dict)
            or not re.fullmatch(r"[\w.-]{1,100}", item.get("service", ""))
            or not re.fullmatch(r"/[\w./{}~-]{1,240}", item.get("path", ""))
            or item.get("method", "?") not in ("?", "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
            or item.get("source") not in ("client", "observed")
        ):
            invalid("引用清单仅允许服务名、静态路径、方法和来源", 422)
        refs.append(
            {
                "service": item["service"],
                "method": item.get("method", "?"),
                "path": item["path"],
                "source": item["source"],
            }
        )
    return {"name": name, "digest": stable_digest(refs), "references": refs, "operations": []}


def _parse(name: str, raw: str) -> dict:
    if not re.fullmatch(r"[\w.-]{1,150}\.json", name, re.I):
        invalid("服务文件名请使用字母、数字、中文、点、横线或下划线", 422)
    try:
        doc = json.loads(raw.lstrip("\ufeff"))
        if isinstance(doc, dict) and set(doc) == {"references"}:
            return _references(name, doc["references"])
        if not isinstance(doc, dict) or not (doc.get("openapi") or doc.get("swagger")):
            invalid("请使用 OpenAPI 或 Swagger JSON", 422)
        ops: list[dict] = []
        total = 0
        for ep in _endpoints(doc, index_only=True):
            group = _ref(doc, doc["paths"][ep["path"]])
            op = next(v for name, v in group.items() if name.upper() == ep["method"])
            body = _body(doc, op)
            total += len(body) + len(ep["fields"])
            if len(ops) >= MAX_ITEMS or total > 50000:
                invalid("契约操作或字段过多，请按服务拆分", 422)
            ep["summary"] = redact_text(ep["summary"])
            if ep["method"] == "GET" and _UNSAFE.search(ep["path"] + " " + ep["summary"]):
                ep["redline"] = True
                ep["readonly_hint"] = False
            ep["fields"] = _fields_safe(ep["fields"])
            ep["params"] = _fields_safe(ep["params"])
            ep["request_fields"] = _fields_safe(body)
            if any(
                _ref(doc, p).get("required")
                and (
                    _ref(doc, p).get("in") not in ("query", "path") or PRIVATE.search(str(_ref(doc, p).get("name", "")))
                )
                for p in [*group.get("parameters", []), *op.get("parameters", [])]
            ):
                ep["auth_required"] = True
            ep["eligible"] = bool(
                ep["method"] == "GET"
                and not ep["auth_required"]
                and not ep["redline"]
                and not _UNSAFE.search(ep["path"] + " " + ep["summary"])
                and not ep["request_fields"]
                and re.fullmatch(r"/[\w./~-]+", ep["path"])
                and ".." not in ep["path"]
                and "//" not in ep["path"]
                and all(p["in"] == "query" for p in ep["params"])
            )
            ops.append(ep)
        if not ops:
            invalid(f"{name} 没有可解析操作", 422)
        return {"name": name, "digest": stable_digest(doc), "operations": ops}
    except (AttributeError, TypeError, ValueError, KeyError, RecursionError) as exc:
        raise APIException(code=422, msg=f"{name} 的契约格式无效", http_status=422) from exc


def replace(db: Session, scope: KnowledgeScope, files: dict[str, str], primary: str, actor: str) -> dict:
    from app.qa_agent.business.registry import resolve

    resolve(db, scope)
    if primary not in files or sum(map(len, files.values())) > 5_000_000:
        invalid("请选择当前测试入口对应的服务，文档合计最多 500 万字符", 422)
    docs = [_parse(name, raw) for name, raw in files.items()]
    if len({doc["digest"] for doc in docs}) != len(docs):
        invalid("存在内容相同的接口文档，请去重后导入", 422)
    if any(d["name"] == primary and not d["operations"] for d in docs):
        invalid("请将正式服务契约设为测试入口，引用清单不能用于执行", 422)
    if sum(len(d.get("references", [])) for d in docs) > MAX_ITEMS:
        invalid("引用线索过多", 422)
    enrich(docs)
    row = lookup(db, scope)
    if not row:
        row = QaContractLibrary(id=stable_digest(vars(scope)), **vars(scope), links=[])
        db.add(row)
    old = {d["name"]: d["digest"] for d in row.documents or []}
    if row.primary_service != primary or old.get(primary) != next(d["digest"] for d in docs if d["name"] == primary):
        row.links = []
    row.primary_service = primary
    row.documents = docs
    persist(db)
    write_audit(
        db,
        project_id=scope.project_id,
        username=actor,
        action="qa.business.library",
        target=scope.pack_slug,
        detail=f"{len(docs)} services",
    )
    return overview(row)


def active(row: QaContractLibrary) -> list[dict]:
    return next(d["operations"] for d in row.documents if d["name"] == row.primary_service)


def attach(db: Session, scope: KnowledgeScope, pack: ProjectPackConfig) -> ProjectPackConfig:
    """Make the selected service available to the editor without polluting other versions or agents."""
    row = lookup(db, scope)
    if not row:
        return pack
    operations: dict[tuple[str, str], dict] = {}
    for ep in [*pack.sources.api_catalog, *active(row)]:
        key = (str(ep.get("method", "")).upper(), ep.get("path", ""))
        prior = operations.get(key, {})
        flags = {k: True for k in ("redline", "mention_only", "auth_required") if prior.get(k)}
        operations[key] = {**ep, **flags, "eligible": False} if flags else ep
    return pack.model_copy(
        update={"sources": pack.sources.model_copy(update={"api_catalog": list(operations.values())})}
    )


def overview(row: QaContractLibrary | None) -> dict:
    if not row:
        return {"services": [], "links": []}
    services = []
    for doc in row.documents:
        ops = doc["operations"]
        if not ops:
            continue
        services.append(
            {
                "name": doc["name"],
                "digest": doc["digest"],
                "methods": dict(Counter(ep["method"] for ep in ops)),
                "operations": len(ops),
                "fields": sum(len(ep["fields"]) + len(ep["request_fields"]) for ep in ops),
                "inputs": sum(len(ep.get("candidate_inputs", [])) for ep in ops),
                "quarantine": sum(bool(e.get("quarantined")) for e in ops),
            }
        )
    return {
        "services": services,
        "references": [ref for doc in row.documents for ref in doc.get("references", [])],
        "primary": row.primary_service,
        "generation": row.generation,
        "links": [
            {k: v for k, v in link.items() if k not in ("subjects", "owners", "definition")} for link in row.links
        ],
        "eligible": [ep["path"] for ep in active(row) if ep["eligible"]],
    }


def browse(db: Session, scope: KnowledgeScope, service: str, query: str, offset: int) -> dict:
    assert_version(db, scope.project_id, scope.pack_slug, scope.version_id)
    row = lookup(db, scope)
    if not row:
        return {"total": 0, "items": []}
    operations: list[dict] = next((d["operations"] for d in row.documents if d["name"] == service), [])
    term = query.strip().casefold()
    hits = [
        ep
        for ep in operations
        if not term
        or term
        in " ".join(
            [
                ep["path"],
                ep["method"],
                ep["summary"],
                ep["operation_id"],
                *ep["tags"],
                *(item["meaning"] for item in ep.get("candidate_inputs", [])),
                *(
                    f.get("path", f.get("name", "")) + " " + f["description"]
                    for f in ep["fields"] + ep["params"] + ep["request_fields"]
                ),
            ]
        ).casefold()
    ]
    return {"total": len(hits), "items": hits[offset : offset + 20]}
