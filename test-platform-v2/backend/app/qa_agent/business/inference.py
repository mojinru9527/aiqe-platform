"""Induce typed, object-bound consistency checks from authorized read samples."""

from __future__ import annotations

import re
import time
from collections import defaultdict
from typing import Any

import httpx

from app.core.exceptions import APIException
from app.qa_agent.business.contracts import Definition, Source, SUBJECT
from app.qa_agent.business.evaluate import Missing, read
from app.qa_agent.business.library import active, lookup, overview, persist
from app.qa_agent.business.observations import _next_page, _payload, _response
from app.qa_agent.business.registry import catalog, dependency_digest, invalid, resolve
from app.qa_agent.code_sandbox import build_guard_from_pack
from app.qa_agent.engine.evidence_policy import api_target
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.target_access import api_connection
from app.services.audit_service import write_audit


def key(name: str) -> str:
    return re.sub(r"[_\-.]", "", name).lower()


def vocabulary(ops: list) -> dict[str, str]:
    hints: dict[str, set[str]] = defaultdict(set)
    for op in ops:
        for field in op["params"] + op["fields"]:
            name = key(field.get("name", field.get("path", "")).split(".")[-1])
            desc = re.fullmatch(r"([\u4e00-\u9fff]{2,10})\s*(?:编号|ID)", field.get("description", ""), re.I)
            if not desc and name.endswith("id"):
                desc = re.fullmatch(r"([\u4e00-\u9fff]{2,10})", field.get("description", ""))
            if desc and name.endswith("id") and name != "id":
                hints[name[:-2]].add(desc[1])
    return {n: next(iter(v)) for n, v in hints.items() if len(v) == 1}


def entity(ep: dict) -> str:
    path = ep["path"].split("/")[-1]
    return key(re.sub(r"^(?:get|query|list|hot|popular|grouped)[_-]?", "", path, flags=re.I)).removesuffix("s")


def _identity(op: dict, fields: set[str]) -> str:
    if "id" in fields:
        return "id"
    keys = [f for f in fields if "." not in f and key(f).endswith("id")]
    direct = [f for f in keys if key(f) == entity(op) + "id"]
    return direct[0] if len(direct) == 1 else keys[0] if len(keys) == 1 else ""


def _scalars(op: dict, prefix: str) -> dict[str, str]:
    return {
        f["path"][len(prefix) :]: f["type"]
        for f in op["fields"]
        if f["path"].startswith(prefix)
        and f["type"] in ("string", "integer", "number", "boolean")
        and re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", f["path"][len(prefix) :])
    }


def _collections(op: dict):
    prefixes = {f["path"] for f in op["fields"] if f["type"] == "array" and f["path"].count("[]") <= 1}
    if any(f["path"].startswith("[].") for f in op["fields"]):
        prefixes.add("")
    for path in sorted(prefixes):
        fields = _scalars(op, path + "[].")
        ident = _identity(op, set(fields))
        if ident:
            yield path, fields, ident


def _targets(op: dict):
    required = [p for p in op["params"] if p["required"]]
    if len(required) != 1 or required[0]["type"] not in ("integer", "string"):
        return
    param = required[0]["name"]
    name = key(param)
    if name in ("id", "ids"):
        concept = entity(op)
    elif name.endswith("id"):
        concept = name[:-2]
    else:
        return
    if len(concept) < 2:
        return
    for prefix in ("", "data.", "result.", "data[].", "result[].", "[]."):
        fields = _scalars(op, prefix)
        ids = [n for n in fields if key(n) in {"id", concept + "id"}]
        if len(ids) == 1:
            yield concept, param, prefix, fields, ids[0]


def _align(fields, other, concept, foreign, root):
    # Only compare non-secret, typed descriptive attributes with a common owner.
    # Never infer an obligation from equality of unrelated amounts or counters.
    role = key(foreign)[:-2]
    pairs = []
    for target, kind in other.items():
        suffix = key(target)
        if suffix not in {
            "name",
            "title",
            "label",
            "nameen",
            "englishname",
            "displayname",
            "status",
            "category",
            "code",
        }:
            continue
        options = {suffix} if root else {role + suffix}
        left = [name for name, t in fields.items() if key(name) in options and t == kind]
        if len(left) == 1:
            pairs.append((left[0], target))
    return sorted(pairs, key=lambda pair: (key(pair[1]) not in ("name", "title", "label"), pair[1]))


def candidates(roots, details):
    for op in roots:
        for path, fields, ident in _collections(op):
            for target in details:
                for concept, param, prefix, other, owner in _targets(target):
                    for foreign in sorted(fields):
                        if (
                            "." in foreign
                            or fields[foreign] != other[owner]
                            or fields[foreign] not in ("string", "integer")
                        ):
                            continue
                        same = foreign == ident
                        direct = key(foreign) == concept + "id" or (
                            foreign == "id"
                            and (concept == entity(op) or key(path.split(".")[-1]).removesuffix("s") == concept)
                        )
                        if not direct and not (not same and key(foreign).endswith(concept + "id")):
                            continue
                        pairs = _align(fields, other, concept, foreign, same)
                        if pairs:
                            yield op, path, ident, target, param, prefix, owner, foreign, pairs


def _records(data: Any, src: Source) -> list:
    value = _payload(data, src)
    if not src.collection:
        value = [value]
    packet: dict = {}
    if not isinstance(value, list) or not 1 <= len(value) <= 5000 or not all(isinstance(v, dict) for v in value):
        raise Missing("缺少有效对象集合")
    if _next_page(data, src, packet) is not None or packet.get("total", len(value)) != len(value):
        raise Missing("集合不完整")
    return value


def _title(root, ident, path, vocab):
    noun = entity(root) if ident == "id" else key(ident)[:-2]
    term = vocab.get(noun, noun)
    name = root["path"].split("/")[-1]
    if re.fullmatch(r"[\u4e00-\u9fff]{2,32}", root["summary"]):
        return root["summary"]
    tokens = re.split(r"[-_]", name.lower())
    if len(tokens) > 2 and tokens[0] in ("list", "grouped", "hot"):
        words = {**vocab, "hot": "热门", "group": "分组", "grouped": "分组", "popular": "热门"}
        parts = tokens[1:] if tokens[0] == "list" else tokens
        if all(word in words for word in parts):
            suffix = "列表" if tokens[0] == "list" else ""
            return "".join(words[word] for word in parts) + suffix
    if re.match("hot[_-]", name):
        return "热门" + term if "[]" not in path else name + " " + path
    if name.startswith("list_"):
        return term + "热榜" if "hot" in path.lower() else term + "列表"
    return name + " " + path


def _infer(candidate, get, vocab):
    root, path, ident, target, param, prefix, owner, foreign, pairs = candidate
    main = Source(name="main", path=root["path"], rows=path or None, collection=True, complete=True)
    related = Source(
        name="lookup",
        path=target["path"],
        rows=prefix.rstrip(".").removesuffix("[]") or None,
        collection="[]" in prefix,
        complete="[]" in prefix,
        bindings={param: "main." + foreign},
        joins={owner: "main." + foreign},
    )
    records = _records(get(root["path"]), main)
    ids = [read(row, ident) for row in records]
    if len({str(v) for v in ids}) != len(ids) or not all(
        type(v) in (int, str) and re.fullmatch(SUBJECT, str(v)) for v in ids
    ):
        raise Missing("列表业务键不唯一")
    used = set()
    subjects = []
    samples = []
    for row in records:
        ref = read(row, foreign)
        if type(ref) not in (str, int) or not re.fullmatch(SUBJECT, str(ref)) or str(ref) in used:
            continue
        used.add(str(ref))
        found = _records(get(target["path"], param, ref), related)
        if len(found) != 1 or type(read(found[0], owner)) is not type(ref) or read(found[0], owner) != ref:
            raise Missing("详情没有唯一回查列表归属")
        samples.append((row, found[0]))
        subjects.append(stable_digest(str(row[ident])))
        if len(samples) == 3:
            break
    if len(samples) < 3:
        raise Missing("不足三个独立对象")
    verified = []
    for field, attr in pairs:
        try:
            values = [(read(a, field), read(b, attr)) for a, b in samples]
        except Missing:
            continue
        if not all(type(a) in (str, int) and type(a) is type(b) and a == b and str(a).strip() for a, b in values):
            continue
        if len({v[0] for v in values}) < 2:
            continue
        verified.append({"field": attr, "reference": "main." + field})
    if not verified:
        raise Missing("未发现稳定且可区分的对照字段")
    title = _title(root, ident, path, vocab)
    signature = stable_digest([root["path"], path, ident, target["path"], param, foreign, owner])
    name = "observed_" + signature[:16]
    checks = [
        dict(
            id="equal_" + str(i),
            label=p["reference"].removeprefix("main.") + " 与 " + p["field"],
            kind="eq",
            source="lookup",
            **p,
        )
        for i, p in enumerate(verified)
    ]
    rule = Definition(
        rule_key=name,
        title=title + "跨接口一致性",
        aliases=[title],
        subject_label=title,
        identity=ident,
        sources=[main, related],
        checks=checks,
    )
    return {
        "id": name,
        "title": title,
        "root": main.path,
        "rows": path,
        "lookup": related.path,
        "identity": ident,
        "foreign": foreign,
        "param": param,
        "owner": owner,
        "subjects": subjects,
        "owners": sorted(stable_digest(value) for value in used),
        "role": vocab.get(key(foreign)[:-2], ""),
        "support": 3,
        "active": 1,
        "verified_runs": 0,
        "conflicts": 0,
        "blocked": 0,
        "fields": verified,
        "definition": rule.model_dump(mode="json"),
    }


def sample(db, scope, paths, actor, *, generation, extend=False, factory=None):
    pack = resolve(db, scope)
    row = lookup(db, scope)
    if not row or generation != row.generation:
        invalid("项目知识已更新，请刷新后再采样")
    if not paths:
        row.links = []
        persist(db)
        write_audit(
            db,
            project_id=scope.project_id,
            username=actor,
            action="qa.business.clear_sample",
            target=scope.pack_slug,
            detail="撤销采样关系",
        )
        return overview(row)
    ops = active(row)
    allowed = catalog(pack)
    selected = [
        ep for ep in ops if ep["path"] in paths and ep["eligible"] and allowed.get(ep["path"], {}).get("eligible")
    ]
    if len(selected) != len(paths):
        invalid("只能采样已选服务明确允许的公开只读 GET", 422)
    env = pack.environments.get("test")
    if (
        not env
        or not env.api_url
        or scope.environment != "test"
        or env.is_production
        or normalize_origin(env.api_url) in {normalize_origin(u) for u in pack.target_boundary.prod_origins}
    ):
        invalid("请选择隔离测试环境", 422)
    guard = build_guard_from_pack(pack, "test")
    roots = [op for op in selected if not any(p["required"] for p in op["params"])]
    details = [op for op in selected if op not in roots]
    cache: dict[tuple, Any] = {}
    errors = []
    links = []
    start = time.monotonic()
    remaining = 16 * 1024 * 1024
    vocab = vocabulary(ops)

    def get(path, param=None, value=None):
        nonlocal remaining
        cache_key = (path, param, value)
        if cache_key not in cache:
            if len(cache) >= 36 or remaining <= 0 or time.monotonic() - start > 100:
                raise Missing("已达到单次只读采样上限")
            cache[cache_key] = None
            url, options = api_connection(
                api_target(env.api_url, path),
                guard,
                scope.project_id,
                env.api_url,
                env.api_pin_digest,
                resolve=factory is None,
            )
            with factory() if factory else httpx.Client(timeout=8, trust_env=False) as client:
                with client.stream(
                    "GET", url, params={param: value} if param else {}, follow_redirects=False, **options
                ) as response:
                    data, _, size = _response(response, min(remaining, pack.target_boundary.max_response_bytes))
                    remaining -= size
                    cache[cache_key] = data
        if cache[cache_key] is None:
            raise Missing("入口未返回可核验数据")
        return cache[cache_key]

    for idx, candidate in enumerate(candidates(roots, details)):
        if idx >= 80:
            invalid("候选过多，请缩小学习范围", 422)
        try:
            link = _infer(candidate, get, vocab)
            link["digest"] = dependency_digest(db, scope, pack, Definition.model_validate(link["definition"]))
            links.append(link)
        except (Missing, APIException, httpx.HTTPError, ValueError, OSError) as exc:
            reason = str(exc) if isinstance(exc, Missing) else "访问受限或响应无效"
            errors.append({"path": candidate[0]["path"], "rows": candidate[1], "reason": reason})
    # A smaller or inconclusive sample cannot silently weaken a previously learned plan.
    fresh = {link["id"]: link for link in links}
    combined = []
    for old in row.links:
        if old["root"] not in paths or old["lookup"] not in paths:
            if extend:
                combined.append(old)
            continue
        found = fresh.pop(old["id"], None)
        retained = dict(old)
        if not found or old["digest"] != found["digest"] or old["fields"] != found["fields"]:
            retained["suspended"] = True
            errors.append({"path": old["root"], "rows": old["rows"], "reason": "未复现原有字段关系，已暂停该组核对"})
        else:
            retained.pop("suspended", None)
            retained.update({k: found[k] for k in ("title", "definition", "role")})
        combined.append(retained)
    row.links = [*combined, *fresh.values()]
    persist(db)
    write_audit(
        db,
        project_id=scope.project_id,
        username=actor,
        action="qa.business.sample",
        target=scope.pack_slug,
        detail=f"{len(cache)} reads; {len(links)} relations",
    )
    return {**overview(row), "errors": errors, "requests": len(cache)}
