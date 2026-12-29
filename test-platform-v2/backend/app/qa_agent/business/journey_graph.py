"""Join granted operation families to independently observed list/detail edges."""

import re

from app.qa_agent.business.registry import invalid


def candidate_edges(row, kind, source):
    prefix = "data.records[]."
    keys = {
        f["path"][len(prefix) :]
        for f in source["fields"]
        if f["path"].startswith(prefix) and f["type"] in ("string", "integer")
    }
    edges = []
    for edge in row.links:
        if edge.get("suspended") or edge.get("disputed") or edge["identity"] != edge["foreign"]:
            continue
        if "[]" in edge["rows"]:
            continue
        tokens = re.split("[/_-]", edge["root"].lower())
        if not {kind.lower(), kind.lower() + "s"}.intersection(tokens):
            continue
        # A detail key can bridge an alias in the catalog. Prefer exact matches.
        key = next((k for k in [edge["identity"], edge["owner"]] if k in keys), None)
        if key and any(p["reference"][5:] in keys for p in edge["fields"][: edge["active"]]):
            edges.append((edge, key))
    # Prefer the canonical full page to a featured subset of the same projection.
    if len({(e["root"], e["lookup"], e["identity"], key) for e, key in edges}) == 1 and len(edges) > 1:
        edges = [pair for pair in edges if pair[0]["rows"] == "data.records"]
    return edges


def suggestions(row):
    """Offline candidates have no authority. Scan only contract metadata and learned edges."""
    result = []
    if not row:
        return result
    for doc in row.documents:
        safe = [a for a in doc["operations"] if not a.get("redline") and not a.get("quarantined")]
        actions = {a["path"]: a for a in safe if a["method"] == "POST"}
        for source in safe:
            m = re.fullmatch(r"(/[a-zA-Z0-9_/-]*/|/)list_([a-zA-Z0-9]+)_([a-zA-Z0-9]+)", source["path"])
            if not m or source["method"] not in ("GET", "POST"):
                continue
            action = actions.get(m[1] + m[2])
            if not action or not {"page", "size"} <= {x["name"] for x in source["params"] if x["in"] == "query"}:
                continue
            args = [x["name"] for x in action["params"] if x["required"] and x["in"] == "query"]
            states = [
                x["path"] for x in action["fields"] if x["type"] == "string" and re.fullmatch(r"data[.]\w+", x["path"])
            ]
            if len(states) != 1 or not any(a.lower().endswith("id") for a in args):
                continue
            edges = candidate_edges(row, m[3], source)
            hint = None
            if len(edges) == 1:
                e, key = edges[0]
                hint = dict(root=e["root"], detail=e["lookup"], source_key=e["identity"], listing_key=key)
            result.append(
                dict(
                    service=doc["name"],
                    listing=source["path"],
                    method=source["method"],
                    action=action["path"],
                    kind=m[3],
                    parameters=args,
                    state=states[0],
                    match=hint,
                    ambiguous=len(edges) > 1,
                )
            )
            if len(result) >= 50:
                return result
    return result


def discover(row, grant):
    from app.qa_agent.business.journeys import Membership, _operation

    if not row:
        invalid("未找到已导入契约")
    docs = {d["name"]: d for d in row.documents if d["operations"]}
    result = []
    for family in grant.families:
        if family.service not in docs or family.selector in family.fixed:
            invalid("授权服务或类型参数无效")
        kinds = [*family.members, *family.queries]
        if len(set(k.lower() for k in kinds)) != len(kinds):
            invalid("查询与写入范围重复")
        for kind in kinds:
            listing = family.listing_prefix + kind.lower()
            source = _operation(docs, family.service, family.listing_method, listing)
            args = dict(service=family.service, listing=listing, listing_method=family.listing_method, discovered=True)
            if kind in family.queries:
                result.append(Membership(**args, label=family.queries[kind], listing_key="id"))
                continue
            action = _operation(docs, family.service, "POST", family.toggle)
            if not family.selector:
                selectors = [
                    x["name"]
                    for x in action["params"]
                    if x["in"] == "query"
                    and x["required"]
                    and x["name"] not in family.fixed
                    and x["name"].lower().endswith(("type", "kind"))
                ]
                if len(selectors) != 1:
                    invalid("需要唯一的对象类型参数")
                family.selector = selectors[0]
            fixed = {**family.fixed, family.selector: kind}
            params = [
                x["name"] for x in action["params"] if x["in"] == "query" and x["required"] and x["name"] not in fixed
            ]
            states = [
                f["path"][5:]
                for f in action["fields"]
                if re.fullmatch(r"data\.[A-Za-z0-9_]+", f["path"]) and f["type"] == "string"
            ]
            if len(params) != 1 or len(states) != 1:
                invalid("写入对象参数或返回状态不唯一")
            edges = candidate_edges(row, kind, source)
            if len(edges) != 1:
                invalid("无法从已验证关系中唯一确定候选列表与回读键")
            link, key = edges[0]
            result.append(
                Membership(
                    **args,
                    label=family.members[kind],
                    catalog=link["root"],
                    collection=link["rows"],
                    write=family.toggle,
                    undo=family.toggle,
                    param=params[0],
                    fixed=fixed,
                    state=states[0],
                    listing_key=key,
                )
            )
    return result


def learned_machine(events):
    # Only fully restored traces from different subjects carry votes.
    codes = {}
    peers = {}
    for event in events:
        if event.get("path") != ["absent", "present", "absent"]:
            continue
        pair = tuple(event.get("signals", []))
        if len(set(pair)) != 2 or len(pair) != 2:
            continue
        codes.setdefault(pair, set()).add(event["subject"])
        for label, key in event.get("neighbors", {}).items():
            peers.setdefault((label, key), set()).add(event["subject"])
    support = max(map(len, codes.values()), default=0)
    confirmed = len(codes) == 1 and support >= 2
    return dict(
        samples=support,
        conflict=len(codes) > 1,
        signals=list(next(iter(codes))) if confirmed else [],
        neighbors={label: key for (label, key), subjects in sorted(peers.items()) if confirmed and len(subjects) >= 2},
    )


def compile_steps(nodes, writing, witnesses):
    steps = []
    for node in nodes:
        label = node["label"]
        chain = ["登录并核对两账号"]
        if node.get("recovery"):
            chain.append("连续失败后独立复核两账号身份")
        if node.get("log_errors"):
            chain.append("比对原失败追踪 · " + "、".join(node["log_errors"]))
        chain.append("读取完整集合")
        if witnesses:
            chain.append("核对" + "、".join(w.label for w in witnesses))
        if writing:
            chain.append("沿列表和详情选择对象")
            if node["neighbors"]:
                chain.append("建立隔离基线 " + "、".join(node["neighbors"]))
            chain += ["写入并回读", "验证账号隔离"]
            if node["ownership"]:
                chain.append("切回原账号复查")
            if node["active"]:
                chain.append("核对" + "、".join(node["active"]))
            chain.append("补偿并核对双方原状态")
            if node["signals"]:
                chain.append("复验已学状态转换和恢复持久性")
        chain.append("退出并验证会话失效")
        for action in chain:
            steps.append(dict(flow=label, action=action, depends_on=len(steps) or None, id=len(steps) + 1))
    return steps


def choose_pair(db, scope, pack, grant):
    """Prefer verified neighbors, then under-tested siblings sharing a write operation."""
    from itertools import combinations
    from app.qa_agent.business.journeys import history, resolve_flow
    from app.core.exceptions import APIException

    candidates = []
    for flow in grant.flows:
        if not flow.write:
            continue
        try:
            spec = resolve_flow(db, scope, pack, grant, flow)
        except APIException:
            continue
        state = history(db, scope, spec["key"])
        if state["machine"]["conflict"] or state["conflicts"]:
            continue
        candidates.append((flow, spec, state))
    ranked = []
    for (a, x, left), (b, y, right) in combinations(candidates, 2):
        if a.listing == b.listing or (a.service, a.write, a.undo) != (b.service, b.write, b.undo):
            continue
        mutual = (
            left["machine"]["neighbors"].get(b.label) == y["key"]
            and right["machine"]["neighbors"].get(a.label) == x["key"]
        )
        ranked.append(((not mutual, left["support"] + right["support"], a.label, b.label), [a, b]))
    if not ranked:
        invalid("缺少可交叉验证的两条独立流程")
    return min(ranked, key=lambda entry: entry[0])[1]


def observation_plan(db, scope, pack, grant, query, context):
    """Plan reads of named service observations without requiring a membership goal."""
    from app.qa_agent.business.journeys import resolve_flow, history
    from app.qa_agent.pack_loader import stable_digest

    previous = str(context.get("rule_key", ""))
    follow = context.get("parent_run_id") and previous.startswith("journey_watch:")
    labels = [w.label for w in grant.witnesses if w.label in query]
    if not labels and follow and re.search("再查|再测|上次", query):
        labels = previous.split(":", 1)[1].split("、")
    if not labels:
        return None
    rest = query
    for name in labels:
        rest = rest.replace(name, "")
    rest = re.sub(
        r"请|帮我|登录|退出|核对|检查|验证|跨服务|鉴权|只读|再查|再测|上次|查询|两个账号|保持不变|稳定性|复查|身份|和|与|并|后|的|[，。、\s]",
        "",
        rest,
    )
    if rest or not re.search("查询|只读|再查|再测", query) or not set(labels) <= {w.label for w in grant.witnesses}:
        invalid("关联服务只支持已授权的只读稳定性检查")
    # Logout verification still needs a known, protected probe. No new route is granted.
    probe = grant.flows[0] if grant.flows else None
    spec = resolve_flow(db, scope, pack, grant, probe)
    key = stable_digest(["observations", spec["key"], labels])
    reads = history(db, scope, key)["reads"]
    label = "、".join(labels)
    actions = ["登录并核对两账号", *("采集" + name for name in labels), "复查两个账号的状态或业务键集合"]
    if reads >= 2:
        actions += ["重新核对身份后复验已学稳定性"]
    actions += ["退出并用" + (probe.label if probe else "身份") + "接口验证会话失效"]
    steps = [dict(flow=label, action=action, depends_on=i or None, id=i + 1) for i, action in enumerate(actions)]
    node = dict(
        label=label,
        probe=probe.label if probe else None,
        probe_key=spec["key"],
        observe=labels,
        key=key,
        reads=reads,
        neighbors={},
        active=[],
    )
    plan = dict(
        origin="journey",
        scope=vars(scope),
        instruction=query,
        label=label,
        subject="",
        write=False,
        nodes=[node],
        steps=steps,
    )
    sources = [
        dict(s, name="退出后失效检查" if s["name"] == "归属" else s["name"])
        for s in spec["sources"]
        if s["name"] in ("登录", "身份", "退出", "归属", *labels)
    ]
    binding = dict(
        origin="journey",
        rule_key="journey_watch:" + label,
        title=label + "稳定性检查",
        subject="两个测试账号",
        write=False,
        sources=sources,
        identity=grant.auth.owner,
        steps=steps,
        checks=[],
        missing=[],
        edge_ids=[key],
        relations=[key],
        reads=reads,
        digest=stable_digest(plan),
    )
    return {"plan": plan, "business_binding": binding}
