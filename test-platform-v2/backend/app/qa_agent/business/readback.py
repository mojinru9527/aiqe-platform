"""Two-principal readback. Response values stay in this call frame."""

import re
from decimal import Decimal

from app.qa_agent.business.contracts import SUBJECT
from app.qa_agent.business.observations import BusinessStatus


def _scalar(value):
    return type(value) in (bool, int, str, Decimal) and (type(value) is not str or value.strip())


def _same(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same(x, y) for x, y in zip(left, right, strict=True))
    return left == right


def _shape(reply, expected, require):
    keys = [k for k in ("data", "detail", "items") if k in reply]
    if not keys and not expected:
        # Distinguish a single undocumented payload from metadata. Do not persist
        # user-controlled field names or consider arbitrary messages a success.
        keys = list(
            reply.keys()
            - {
                "status",
                "code",
                "success",
                "ok",
                "msg",
                "message",
                "traceId",
                "timestamp",
                "total",
                "pages",
                "current",
                "hasMore",
                "has_more",
                "size",
            }
        )
        require(
            len(keys) == 1
            and re.fullmatch("[a-zA-Z][a-zA-Z0-9_]{1,38}", keys[0])
            and not re.search("secret|token|password|auth|session|error|cookie|key|detail|trace|message", keys[0], re.I)
            and isinstance(reply[keys[0]], (dict, list))
        )
    require(len(keys) == 1)
    key = keys[0]
    value = reply[key]
    if key not in ("data", "detail", "items"):
        from app.qa_agent.pack_loader import stable_digest

        key = "扩展字段-" + stable_digest(key)[:12]
    if expected:
        require(
            key == "data"
            and type(value)
            in {
                "boolean": (bool,),
                "integer": (int,),
                "string": (str,),
                "object": (dict,),
                "array": (list,),
                "number": (int, Decimal),
            }.get(expected, ())
        )
    box = reply
    if isinstance(value, dict) and "records" in value:
        box = value
        value = box["records"]
        key += ".records"
    if isinstance(value, list):
        require(
            len(value) <= 500
            and not box.get("hasMore")
            and not box.get("has_more")
            and type(box.get("total")) is int
            and box["total"] == len(value)
            and type(box.get("pages", 1)) is int
            and box.get("pages", 1) in ((1,) if value else (0, 1))
            and type(box.get("current", 1)) is int
            and box.get("current", 1) == 1
        )
        return value, key + " · 完整集合"
    if isinstance(value, dict):
        require(value and "total" not in value and not value.get("hasMore"))
        return value, key + " · 对象"
    require(_scalar(value))
    return value, key + " · " + type(value).__name__


def inspect_reads(trial, owners, require):
    cache = {}
    learned = trial.plan["patterns"]
    trial.patterns = []
    for item in trial.plan["inspect"]:
        name = item["label"]
        route = (item["service"], "GET", item["path"])
        if item.get("source") and not all(cache[tuple(item["source"]), i] for i in (0, 1)):
            trial.check(name + " · 列表为空，未验证详情与业务键", "BLOCKED")
            continue
        for choice in item.get("values", [None]):
            trial.stage = name + " · 核对完整响应"
            baseline = []
            kinds = set()
            count = 3 if learned or trial.plan.get("previous") else 2
            for turn in range(count):
                for i, owner in enumerate(owners):
                    require(not trial.cancelled())
                    args = {}
                    if item.get("owner"):
                        args[item["param"]] = owner
                    if choice is not None:
                        args[item["param"]] = choice
                    if item.get("source"):
                        records = cache[tuple(item["source"]), i]
                        key = item["param"]
                        ids = [row[key] for row in records]
                        require(
                            all(type(v) in (int, str) and re.fullmatch(SUBJECT, str(v)) for v in ids)
                            and len(set(map(str, ids))) == len(ids)
                        )
                        # Keep the same subject across both principals' repeated observations.
                        root = records[trial.plan["reads"] % len(records)]
                        args[key] = root[key]
                    try:
                        reply = trial.call(*route, headers=trial.sessions[i], params=args)
                    except BusinessStatus:
                        if item.get("markers"):
                            trial.stage += " · 源码未见身份接口的 " + ", ".join(item["markers"]) + " 注解，原因待查"
                        raise
                    value, shape = _shape(reply, item["shape"], require)
                    if item.get("domain"):
                        if type(value) is not str or value not in item["domain"]:
                            trial.check(name + " · 返回值未在源码枚举中得到印证", "BLOCKED")
                            return
                        shape += " · 源码枚举吻合"
                    kinds.add(shape)
                    if item.get("owner") and item["param"] == item["owner"]:
                        require(isinstance(value, dict) and value[item["owner"]] == owner)
                    if item.get("source"):
                        require(isinstance(value, dict) and _same(value[item.get("detail_key", key)], root[key]))
                        for field in item["fields"]:
                            require(
                                _scalar(root[field])
                                and type(root[field]) is type(value[field])
                                and root[field] == value[field]
                            )
                    if not turn:
                        baseline.append(value)
                        cache[route, i] = value
                    elif not _same(baseline[i], value):
                        trial.check(name + " · 重读结果变化，未证明稳定性", "BLOCKED")
                        return
            require(len(kinds) == 1)
            pattern = name + " · " + kinds.pop()
            if choice is not None:
                pattern += " · " + item["param"] + "=" + choice
            trial.patterns.append(pattern)
            if learned and trial.patterns != learned[: len(trial.patterns)]:
                trial.drift = True
                trial.check(name + " · 与已学响应结构不符", "FAIL")
                return
            if item.get("source"):
                trial.check(name + " · 业务键和共有字段一致")
            trial.check(
                ("复用已学结构 · " if learned else "实测 · ") + pattern + (" · 空集合" if baseline == [[], []] else "")
            )
    if learned and trial.patterns != learned:
        trial.check("已学响应结构缺证", "BLOCKED")
    if previous := trial.plan.get("previous"):
        from app.qa_agent.business.corrections import compatible

        if all(c["passed"] for c in trial.checks) and compatible(previous, trial.patterns):
            trial.recheck = trial.patterns
            trial.check("旧关系已暂停 · 完成独立复验，保留原失败结论", "BLOCKED")
        else:
            trial.check("字段类型或业务含义变化，禁止自动替换关系", "BLOCKED")
