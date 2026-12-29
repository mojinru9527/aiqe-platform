"""Compile read-only journeys from bounded operator grants, contracts and source hints."""

import re

from app.core.exceptions import APIException
from app.qa_agent.business.library import lookup
from app.qa_agent.business.corrections import insights, reduce_history
from app.qa_agent.business.process_graph import evidence, replay_plan
from app.qa_agent.business.registry import invalid
from app.qa_agent.code_sandbox import build_guard_from_pack
from app.qa_agent.pack_loader import stable_digest


def _label(op):
    summary = op.get("summary") or ""
    quoted = re.findall(r"['‘「]([\w-]{2,36})['’」]", summary)
    for name in (summary, quoted[0] if len(quoted) == 1 else "", op["path"].split("/")[-1]):
        if name and re.fullmatch(r"[\w-]{2,36}", name):
            return name
    invalid("缺少可识别的接口名称")


def _field_map(op, prefix):
    return {p["path"][len(prefix) :]: p["type"] for p in op["fields"] if p["path"].startswith(prefix)}


def _parameters(op):
    required = [p for p in op["params"] if p["required"]]
    if len(required) > 1 or any(
        p["in"] != "query" or not re.fullmatch(r"[A-Za-z]\w{0,48}", p["name"]) for p in required
    ):
        invalid("无法证明查询参数的来源")
    return required[0] if required else None


def _operations(graph, grant, pack):
    guard = build_guard_from_pack(pack, "test")
    reads = {}
    for service, paths in grant.discovery.reads.items():
        for path in paths:
            key = service, "GET", path
            op = graph["known"].get(key)
            if (
                not op
                or op["redline"]
                or "//" in path
                or not guard.check_url(grant.services[service].base + path)[0]
                or key in reads
                or len(reads) >= 48
            ):
                invalid("发现范围内有未授权、重复或不可用的只读接口")
            reads[key] = op
    return reads


def _links(graph, reads):
    # Shared data access is a candidate read set, never a grant or assertion of causality.
    groups = {}
    for action, hint in graph["hints"].items():
        if action[1] == "GET" or not hint.outcomes or graph["known"][action]["redline"]:
            continue
        related = []
        for route in reads:
            query = graph["hints"].get(route)
            if not query or route[0] != action[0]:
                continue
            common = set(query.stores) & set(hint.stores)
            if common and (route[2].rsplit("/", 1)[0] == action[2].rsplit("/", 1)[0] or len(common) >= 2):
                related.append(route)
        if len(related) >= 2:
            groups[action] = related
    return groups


def _infer(route, reads, grant, selected):
    op = reads[route]
    param = _parameters(op)
    query = dict(service=route[0], path=route[2], label=_label(op), shape=_field_map(op, "").get("data", ""))
    if not param:
        return query
    key = param["name"]
    query.update(param=key)
    owner = grant.auth.owner
    if key == owner or key.lower() in {"target" + owner.lower(), "current" + owner.lower()}:
        return dict(query, owner=owner)
    fields = _field_map(op, "data.")
    detail_key = key if key in fields else "id"
    producers = []
    domains = set()
    for other, catalog in reads.items():
        if other == route:
            continue
        attrs = _field_map(catalog, "data.records[].")
        if (
            attrs.get(key) == param["type"] == fields.get(detail_key)
            and key.lower().endswith("id")
            and (
                key.lower() != "id"
                or (other[0] == route[0] and other[2].rsplit("/", 1)[0] == route[2].rsplit("/", 1)[0])
            )
            and not any(p["required"] for p in catalog["params"])
        ):
            shared = sorted(
                k
                for k, t in attrs.items()
                if k not in (key, detail_key)
                and fields.get(k) == t
                and t in ("string", "integer", "boolean")
                and re.fullmatch(r"[A-Za-z]\w{0,48}", k)
                and not re.search("secret|token|password", k, re.I)
            )
            if shared:
                producers.append((other, shared))
        if other in selected and other[0] == route[0] and param["type"] == "integer" and attrs.get(key) == "integer":
            for f in catalog["fields"]:
                if f["path"] == "data.records[]." + key:
                    numbers = re.findall(r"(?<![\w.-])\d{1,2}(?=\s+[^\d\s])", f.get("description", ""))
                    if 2 <= len(set(numbers)) <= 4:
                        domains.add(tuple(sorted(set(numbers))))
    if len(producers) == 1:
        source, shared = producers[0]
        if detail_key != key:
            query["detail_key"] = detail_key
        return dict(query, source=list(source), fields=shared)
    if not producers and len(domains) == 1 and key.lower() in ("type", "kind", "category"):
        return dict(query, values=list(next(iter(domains))))
    invalid("缺少唯一的参数来源或有限枚举，未猜测业务编号")


def _select(query, context, reads, groups, graph):
    previous = context.get("rule_key", "")
    follow = context.get("parent_run_id") and str(previous).startswith("journey_read:")
    if (
        follow
        and re.fullmatch(r"(?:请|继续|只读|再查|再测|上次|复查|一次|流程|的|接口|[，。\s])+", query)
        and re.search("再查|再测|复查", query)
    ):
        labels = previous.split(":", 1)[1].split("+")
        query = "只读核对" + "、".join(labels)
    if not re.search("只读|只查", query):
        return None
    selected = []
    rest = query
    names = {}
    for route, op in reads.items():
        names.setdefault(_label(op), set()).add(route)
        hint = graph["hints"].get(route)
        if hint and hint.meaning:
            names.setdefault(hint.meaning, set()).add(route)
    for label in sorted(names, key=lambda x: -len(x)):
        if label in rest:
            if len(names[label]) != 1:
                invalid("只读目标名称不唯一")
            rest = rest.replace(label, "")
            route = next(iter(names[label]))
            if route not in selected:
                selected.append(route)
    for action, related in groups.items():
        phrase = _label(graph["known"][action]) + "关联流程"
        if phrase in rest:
            if selected or sum(_label(graph["known"][a]) + "关联流程" == phrase for a in groups) != 1:
                invalid("关联流程目标不唯一")
            rest = rest.replace(phrase, "")
            selected.extend(related)
    if not selected:
        return None
    if re.sub(
        r"跨服务|只读|只查|自主发现|查询|验证|核对|测试|检查|登录|退出|请|帮我|根据|知识图谱|复查|两个账号|稳定性|和|、|与|并|的|[，。\s]",
        "",
        rest,
    ):
        invalid("只读目标中含有无法核验的要求")
    return selected


def _read_scope(scope, grant):
    return stable_digest([vars(scope), grant.model_dump(exclude={"discovery"}), grant.discovery.reads])


def _learned(db, scope, grant):
    from sqlalchemy import select
    from app.models.qa_governance import QaKnowledgeFeedbackLog as Signal

    rows = db.scalars(
        select(Signal.payload_json)
        .filter_by(project_id=scope.project_id, version_id=scope.version_id, item_type="journey")
        .where(Signal.payload_json["read_scope"].as_string() == _read_scope(scope, grant))
        .order_by(Signal.applied_at.desc(), Signal.id.desc())
        .limit(200)
    )
    entries = {}
    for fact in rows:
        entries.setdefault(fact["relation"], []).append(fact)
    return [
        dict(
            label=items[0]["label"],
            patterns=state["patterns"] or items[0]["patterns"],
            confirmed=bool(state["patterns"]),
        )
        for items in list(entries.values())[:20]
        if (state := reduce_history(reversed(items)))["patterns"]
        or (items[0].get("patterns") and not state["previous"])
    ]


def _with_runs(graph, db, scope, pack, grant):
    """Fold verified and restored live traces into the same path index as offline evidence."""
    from app.qa_agent.business.journeys import history, resolve_flow
    from app.qa_agent.business.process_graph import Event, machines

    events = []
    for flow in grant.flows:
        if not flow.write:
            continue
        spec = resolve_flow(db, scope, pack, grant, flow)
        state = history(db, scope, spec["key"])
        if not state["machine"]["signals"]:
            continue
        for subject, path in state["traces"].items():
            if len(path) != 3:
                continue
            for i, action in enumerate((flow.write, flow.undo)):
                events.append(
                    Event(
                        case=stable_digest([spec["key"], subject]),
                        step=i + 1,
                        machine=flow.label,
                        before=path[i],
                        after=path[i + 1],
                        service=flow.service,
                        method="POST",
                        path=action,
                        code=200,
                        final=i == 1,
                    )
                )
    paths, rejected = machines(events, graph["known"])
    graph["paths"].extend(paths)
    graph["rejected"] += rejected
    graph["digest"] = stable_digest([graph["digest"], paths])


def discover_plan(db, scope, pack, grant, query, context):
    from app.qa_agent.business.journeys import history, resolve_flow

    graph = evidence(grant, lookup(db, scope), scope)
    match = re.fullmatch(r"(?:请)?(?:按知识图谱)?(?:只读)?复盘([\w.-]{1,90})从([\w.-]{1,90})到([\w.-]{1,90})", query)
    if match:
        _with_runs(graph, db, scope, pack, grant)
        return replay_plan(graph, scope, query, match)
    reads = _operations(graph, grant, pack)
    selected = _select(query, context, reads, _links(graph, reads), graph)
    if not selected:
        return None
    routes = {}
    for route in selected:
        entry = _infer(route, reads, grant, selected)
        if "source" in entry:
            source = tuple(entry["source"])
            routes[source] = _infer(source, reads, grant, selected)
        routes[route] = entry
    if len(routes) > 8 or sum(len(q.get("values", [0])) for q in routes.values()) > 10:
        invalid("请缩小本轮核对范围")
    probe = grant.flows[0] if grant.flows else None
    spec = resolve_flow(db, scope, pack, grant, probe)
    ordered = sorted(routes.values(), key=lambda r: ("source" in r, r["service"], r["path"]))
    auth = grant.auth
    profile = graph["hints"].get((auth.service, "GET", auth.profile))
    for route, item in routes.items():
        if profile and route[0] == auth.service and (candidate := graph["hints"].get(route)):
            missing = sorted(set(profile.markers) - set(candidate.markers))
            if missing:
                item["markers"] = missing
        if (hint := graph["hints"].get(route)) and hint.domain:
            item["domain"] = hint.domain
    key = stable_digest(["read", _read_scope(scope, grant), spec["key"], ordered])
    state = history(db, scope, key)
    label = "+".join(item["label"] for item in ordered)
    sources = [
        dict(s, name="退出后失效检查" if s["name"] == "归属" else s["name"])
        for s in spec["sources"]
        if s["name"] in ("登录", "身份", "退出", "归属")
    ]
    actions = ["登录两个账号并核对身份"]
    if state["recovery"]:
        actions.append("连续失败后追加身份对照，保留业务断言")
    if state["previous"]:
        actions.append("暂停旧结构，独立复验候选响应")
    for item in ordered:
        sources.append(
            dict(service=item["service"], method="GET", path=item["path"], name=item["label"], channel="api")
        )
        detail = (
            "按列表业务键回查并比较共有字段"
            if "source" in item
            else "按登录身份回查"
            if "owner" in item
            else "遍历契约枚举"
            if "values" in item
            else "识别响应结构"
        )
        actions.append(item["label"] + " · " + detail + ("并核对源码枚举" if item.get("domain") else ""))
    actions.append("重复读取并逐账号比较")
    if state["patterns"]:
        actions.append("复用已学响应结构，切换账号后再次核验")
    actions.append("退出并确认会话失效")
    steps = [dict(id=i + 1, flow=label, action=a, depends_on=i or None) for i, a in enumerate(actions)]
    node = dict(
        label=label,
        probe=probe.label if probe else None,
        probe_key=spec["key"],
        key=key,
        inspect=ordered,
        read_scope=_read_scope(scope, grant),
        patterns=state["patterns"],
        previous=state["previous"],
        recovery=state["recovery"],
        reads=state["reads"],
        active=[],
        neighbors={},
    )
    plan = dict(
        origin="journey",
        scope=vars(scope),
        instruction=query,
        write=False,
        subject="",
        label=label,
        nodes=[node],
        steps=steps,
        evidence=graph["digest"],
    )
    count = sum(route in graph["hints"] for route in routes)
    binding = dict(
        origin="journey",
        rule_key="journey_read:" + label,
        title=label + "只读核对",
        write=False,
        subject="两个测试账号",
        identity=grant.auth.owner,
        sources=sources,
        steps=steps,
        checks=[],
        missing=[],
        edge_ids=[key],
        relations=[key],
        reads=state["reads"],
        digest=stable_digest(plan),
        selection=f"已匹配 {len(routes)} 个契约、{count} 个源码处理方法。只核验读侧，不推断写入成功。",
    )
    return dict(plan=plan, business_binding=binding)


def describe_evidence(db, scope, pack):
    from app.qa_agent.business.journeys import policy

    try:
        grant = policy(scope, db)
        if not grant or not grant.discovery:
            return None
        graph = evidence(grant, lookup(db, scope), scope)
        reads = _operations(graph, grant, pack)
        from app.qa_agent.business.transaction_book import candidates, SCENARIOS

        groups = _links(graph, reads)
        _with_runs(graph, db, scope, pack, grant)
        return dict(
            learned=_learned(db, scope, grant),
            corrections=insights(db, scope, grant, _read_scope(scope, grant)),
            streams=len(grant.discovery.streams),
            sandbox=[obj["name"] for obj in candidates(graph, grant, pack)],
            scenarios=list(SCENARIOS) if grant.discovery.sandbox else [],
            hints=len(graph["hints"]),
            faults=len(graph["faults"]),
            rejected=graph["rejected"],
            reads=[
                _label(op) + ("（" + h.meaning + "）" if (h := graph["hints"].get(route)) and h.meaning else "")
                for route, op in reads.items()
            ],
            candidates=[
                dict(
                    name=_label(graph["known"][action]),
                    targets=[_label(reads[r]) for r in routes],
                    outcomes=graph["hints"][action].outcomes,
                )
                for action, routes in groups.items()
            ],
            machines=[
                dict(
                    name=p["machine"],
                    states=[p["edges"][0][0], *(edge[-1] for edge in p["edges"])],
                    support=p["support"],
                    confirmed=p["confirmed"],
                    conflict=p["conflict"],
                )
                for p in graph["paths"][:30]
            ],
        )
    except (APIException, ValueError):
        return dict(issue="发现证据不可用，请检查契约与授权")
