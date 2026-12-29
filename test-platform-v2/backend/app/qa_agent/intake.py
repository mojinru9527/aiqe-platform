"""Provenance-preserving document import. Only schema metadata enters the catalog."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from typing import Any, NoReturn
from urllib.parse import urlsplit

import httpx
import yaml

from app.core.exceptions import APIException
from app.qa_agent.code_sandbox import PERMANENT_DENIED_PATHS
from app.qa_agent.eval_revision import parse_requirement_points
from app.qa_agent.target_access import check_target, onboarding_guard

MAX_ITEMS = 2000
MAX_CONTENT = 500_000
_REDLINE = re.compile(
    r"/pay|/payment|/recharge|/withdraw|/refund|/transfer|/delete|/drop|"
    r"支付|充值|提现|退款|资金|扣费|越权|串号|删库|清表|不可逆",
    re.I,
)
_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
_SECRET = re.compile(r"(?i)password|secret|(?:access|refresh|auth)[_-]?token|cookie|credential|api[_-]?key")


def _error(reason: str) -> NoReturn:
    raise APIException(code=422, msg=f"DOCUMENT_INVALID: {reason}", http_status=422)


def _validate_count(count: int) -> None:
    if count > MAX_ITEMS:
        _error(f"共 {count} 条，单次上限 {MAX_ITEMS} 条，超出 {count - MAX_ITEMS} 条。请分批导入，本次未保存")


def _fetch(url: str, allow_private: bool, factory: Callable[[int], httpx.Client] | None) -> str:
    guard = onboarding_guard([url], allow_private)
    check_target(url, guard, resolve=factory is None)
    try:
        with factory(12) if factory else httpx.Client(timeout=12, trust_env=False) as client:
            with client.stream("GET", url, follow_redirects=False) as resp:
                if not 200 <= resp.status_code < 300:
                    _error(f"契约返回 HTTP {resp.status_code}，请直接填写最终地址")
                body = ""
                for text in resp.iter_text():
                    body += text
                    if len(body) > MAX_CONTENT:
                        _error(f"契约超过 {MAX_CONTENT} 字符，请分批导入")
                return body.strip()
    except httpx.HTTPError as exc:
        _error(f"契约获取失败（{type(exc).__name__}）")


def _ref(doc: dict, item: Any) -> dict:
    seen: set[str] = set()
    while isinstance(item, dict) and "$ref" in item:
        ref = str(item["$ref"])
        if ref in seen or not ref.startswith("#/"):
            _error("只支持文档内可解析的引用，请先合并外部定义")
        seen.add(ref)
        item = doc
        # Some Swagger 2 exporters leave slashes in definition names unescaped.
        # Only accept an exact local key when no normal pointer could start there.
        name = ref.removeprefix("#/definitions/")
        definitions = doc.get("definitions")
        if (
            ref.startswith("#/definitions/")
            and "/" in name
            and isinstance(definitions, dict)
            and name in definitions
            and name.split("/", 1)[0] not in definitions
        ):
            item = definitions[name]
            continue
        for segment in ref[2:].split("/"):
            key = segment.replace("~1", "/").replace("~0", "~")
            if not isinstance(item, dict) or key not in item:
                _error(f"引用不存在 {ref[:150]}")
            item = item[key]
    return item if isinstance(item, dict) else {}


def _fields(doc: dict, schema: Any, prefix: str = "", seen: tuple[int, ...] = ()) -> Iterator[dict]:
    node = _ref(doc, schema)
    if not node or id(node) in seen:
        return
    if len(seen) >= 30:
        _error("响应结构超过 30 层，请精简后重试")
    trace = (*seen, id(node))
    if node.get("type") == "array" or "items" in node:
        yield from _fields(doc, node.get("items"), prefix + "[]", trace)
    for name, prop in (node.get("properties") or {}).items():
        if _SECRET.search(str(name)):
            continue
        path = f"{prefix}.{name}" if prefix else str(name)
        field = _ref(doc, prop)
        yield {
            "path": path,
            "type": str(field.get("type") or "unknown"),
            "description": (str(field.get("description") or "").strip() or str(field.get("title") or ""))[:240],
            "format": str(field.get("format") or "")[:64],
        }
        yield from _fields(doc, field, path, trace)
    for sub in node.get("allOf") or []:
        yield from _fields(doc, sub, prefix, trace)


def _endpoints(doc: dict, *, index_only: bool = False) -> Iterator[dict]:
    if not isinstance(doc, dict) or not isinstance(doc.get("paths"), dict):
        _error("未找到合法的 OpenAPI paths，未按需求文档导入")
    for path, raw in doc["paths"].items():
        if str(path).startswith("x-"):
            continue
        malformed = isinstance(path, str) and " " in path and index_only
        clean = path.replace(" ", "") if malformed else path
        if not isinstance(path, str) or not re.fullmatch(r"/(?!/)[^?#\\\s]*", clean):
            _error("契约路径必须为站内路径")
        ops = _ref(doc, raw)
        if not ops:
            _error(f"路径 {path} 缺少操作定义")
        for method, meta in ops.items():
            verb = str(method).lower()
            if verb not in _METHODS:
                continue
            if not isinstance(meta, dict):
                _error(f"操作 {verb} {path} 格式错误")
            summary = str(meta.get("summary") or meta.get("description") or f"{verb.upper()} {path}").strip()
            red = malformed or bool(_REDLINE.search(f"{path} {summary}") or verb == "delete")
            params = {}
            for raw_param in [*(ops.get("parameters") or []), *(meta.get("parameters") or [])]:
                param = _ref(doc, raw_param)
                name = str(param.get("name") or "")
                if param.get("in") not in ("path", "query") or not name or _SECRET.search(name):
                    continue
                params[(param["in"], name)] = {
                    "name": name,
                    "in": param["in"],
                    "required": bool(param.get("required")),
                    "type": _ref(doc, param.get("schema")).get("type") or param.get("type") or "string",
                    "description": str(param.get("description") or "")[:160],
                }
            for name in re.findall(r"\{([\w.-]+)\}", path):
                params.setdefault(("path", name), {"name": name, "in": "path", "required": True, "type": "string"})
            responses = meta.get("responses") or {}
            code = next((k for k in sorted(responses, key=str) if str(k).startswith("2")), "default")
            rsp = _ref(doc, responses.get(code))
            contents = rsp.get("content") or {}
            json_type = next((k for k in contents if "json" in k), "*/*")
            schema = (contents.get(json_type) or {}).get("schema") or rsp.get("schema")
            fields = []
            for field in _fields(doc, schema):
                fields.append(field)
                _validate_count(len(fields))
            yield {
                **({"quarantined": True} if malformed else {}),
                "method": verb.upper(),
                "path": path,
                "summary": summary[:500],
                "redline": red,
                "operation_id": str(meta.get("operationId") or ""),
                "tags": [str(t) for t in meta.get("tags") or []],
                "params": list(params.values()),
                "fields": fields,
                "auth_required": bool(meta.get("security", doc.get("security"))),
                "readonly_hint": verb in ("get", "head") and not red,
            }


def stable_id(prefix: str, key: str) -> str:
    return f"{prefix}-{hashlib.sha256(key.encode()).hexdigest()[:20]}"


def _document(raw: str, name: str, contract: bool) -> dict:
    if not raw or len(raw) > MAX_CONTENT:
        _error(f"文档为空或超过 {MAX_CONTENT} 字符")
    digest = hashlib.sha256(raw.encode()).hexdigest()
    origin = {"source_name": name, "source_digest": digest}
    contract = (
        contract
        or name.lower().endswith((".json", ".yaml", ".yml"))
        or raw.startswith("{")
        or bool(re.search(r"^(?:openapi|swagger):", raw, re.M))
    )
    rules, points, endpoints = [], [], []
    denied = set(PERMANENT_DENIED_PATHS)
    if contract:
        try:
            if raw.startswith("{"):
                doc = json.loads(raw)
            else:
                if any(isinstance(t, yaml.tokens.AliasToken) for t in yaml.scan(raw)):
                    _error("请将 YAML 锚点展开为标准 OpenAPI 引用")
                doc = yaml.safe_load(raw)
            for ep in _endpoints(doc):
                key = f"{ep['method']} {ep['path']}"
                if ep["redline"]:
                    denied.add(ep["path"])
                ep.update(origin)
                endpoints.append(ep)
                summary = ep["summary"]
                rules.append(
                    {
                        **origin,
                        "id": stable_id("API", key),
                        "title": f"[{ep['method']}] {ep['path']} — {summary}"[:220],
                        "detail": f"{key} · {summary}",
                        "redline": ep["redline"],
                        "kind": "contract",
                    }
                )
                points.append(
                    {
                        **origin,
                        "point_id": stable_id("REQ", key),
                        "text": f"接口契约核验：{key}（{summary}）",
                        "priority": "P0" if ep["redline"] else "P1",
                        "targets": ["api"],
                        "dev_status": "IN_DEVELOPMENT"
                        if re.search(r"开发中|未提测|待联调|WIP", summary, re.I)
                        else "READY",
                    }
                )
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, yaml.YAMLError):
            _error("契约语法错误或字段格式不受支持，请修正后重试")
    else:
        clean = "\n".join(
            re.sub(r"^#{1,6}\s*", "", line.strip())
            for line in raw.splitlines()
            if not line.strip().startswith("```") and set(line.strip()) - set("-=| :")
        )
        for pt in parse_requirement_points(clean):
            red = bool(_REDLINE.search(pt.text))
            points.append(
                {
                    **origin,
                    "point_id": stable_id("REQ", pt.text),
                    "text": pt.text,
                    "priority": "P0" if red else pt.priority,
                    "targets": pt.targets,
                    "dev_status": pt.dev_status,
                }
            )
            rules.append(
                {
                    **origin,
                    "id": stable_id("DOC", pt.text),
                    "title": pt.text[:220],
                    "detail": pt.text,
                    "redline": red,
                    "kind": "requirement",
                }
            )
        for method, path in sorted(set(re.findall(r"(GET|POST|PUT|DELETE|PATCH)\s+(/[\w./:{}-]+)", raw))):
            endpoints.append(
                {
                    **origin,
                    "method": method,
                    "path": path,
                    "summary": "PRD 文档提及接口",
                    "redline": bool(_REDLINE.search(path)),
                    "mention_only": True,
                }
            )
    if not rules:
        _error(f"{name} 未解析到需求或接口，请检查文档")
    return {
        "source_type": "openapi" if contract else "prd_markdown",
        "filename": name,
        "digest": digest,
        "rules": rules,
        "requirement_points": points,
        "endpoints": endpoints,
        "suggested_denied_paths": sorted(denied),
    }


def parse_onboarding_document(
    *,
    filename: str = "",
    content: str = "",
    openapi_url: str = "",
    allow_private: bool = False,
    client_factory: Callable[[int], httpx.Client] | None = None,
) -> dict[str, Any]:
    docs = []
    if content.strip():
        docs.append(_document(content.strip(), filename.strip() or "inline-document", False))
    if openapi_url.strip():
        raw = _fetch(openapi_url.strip(), allow_private, client_factory)
        docs.append(_document(raw, urlsplit(openapi_url)._replace(query="", fragment="").geturl(), True))
    if not docs:
        _error("请提供文档正文或 OpenAPI URL")
    sources, rules, points = [], {}, {}
    endpoints: dict[tuple[str, str], dict] = {}
    denied: set[str] = set()
    for doc in docs:
        sources.append(
            {
                "filename": doc["filename"],
                "digest": doc["digest"],
                "source_type": doc["source_type"],
                "rules": len(doc["rules"]),
                "endpoints": len(doc["endpoints"]),
            }
        )
        rules.update({r["id"]: r for r in doc["rules"]})
        points.update({p["point_id"]: p for p in doc["requirement_points"]})
        for ep in doc["endpoints"]:
            key = ep["method"], ep["path"]
            if key in endpoints and not endpoints[key].get("mention_only") and not ep.get("mention_only"):
                old = endpoints[key]
                if any(old.get(k) != v for k, v in ep.items() if not k.startswith("source_")):
                    _error(f"来源间的 {key[0]} {key[1]} 定义冲突，请选择正确契约")
            if key not in endpoints or not ep.get("mention_only"):
                endpoints[key] = ep
        denied.update(doc["suggested_denied_paths"])
    _validate_count(max(len(rules), len(endpoints)))
    return {
        "source_type": docs[0]["source_type"] if len(docs) == 1 else "mixed",
        "filename": "、".join(d["filename"] for d in docs),
        "documents": sources,
        "endpoints": list(endpoints.values()),
        "rules": list(rules.values()),
        "requirement_points": list(points.values()),
        "suggested_denied_paths": sorted(denied),
        "redline_count": sum(int(r["redline"]) for r in rules.values()),
    }


def merge_sources(previous: dict | None, incoming: dict) -> dict:
    """Schema changes replace their own operation. Omitted documents and operations survive."""
    sources = dict(previous or {})
    for key, value in incoming.items():
        if key in ("knowledge_docs", "swagger_urls", "openapi_files"):
            sources[key] = list(dict.fromkeys([*sources.get(key, []), *(value or [])]))
        elif key in ("business_rules", "api_catalog", "documents"):
            unique: dict[str | tuple, dict] = {}
            identity: str | tuple
            for item in [*sources.get(key, []), *(value or [])]:
                if not isinstance(item, dict):
                    _error(f"{key} 需要对象列表")
                if key == "api_catalog":
                    identity = (str(item.get("method", "")).upper(), item.get("path"))
                    if item.get("mention_only") and identity in unique:
                        continue
                elif key == "documents":
                    identity = (item.get("filename"), item.get("digest"))
                else:
                    identity = item.get("id") or stable_id("DOC", str(item.get("title") or "").strip())
                unique[identity] = item
            sources[key] = list(unique.values())
        elif value:
            sources[key] = value
    return sources
