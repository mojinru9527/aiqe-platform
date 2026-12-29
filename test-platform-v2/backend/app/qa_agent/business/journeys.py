"""Operator-bound service journeys. Neither a prompt nor a contract grants a network capability."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.core.exceptions import APIException
from app.models.qa_governance import QaKnowledgeFeedbackLog as Signal
from app.qa_agent.business.contracts import Definition, SUBJECT
from app.qa_agent.business.library import lookup
from app.qa_agent.business.live_logs import Stream
from app.qa_agent.business.corrections import reduce_history
from app.qa_agent.business.journey_graph import compile_steps, learned_machine
from app.qa_agent.business.registry import dependency_digest, invalid
from app.qa_agent.code_sandbox import build_guard_from_pack
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.target_access import api_pin_digest

Route = Annotated[str, Field(pattern=r"^/[a-zA-Z0-9_/-]{1,180}$")]
Key = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,49}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Service(Contract):
    base: str
    digest: str


class SessionSpec(Contract):
    service: str
    login: Route
    logout: Route
    profile: Route
    owner: Key
    token: Key
    headers: dict[str, str] = Field(default_factory=dict)
    token_headers: list[str] = Field(min_length=1, max_length=3)
    token_prefix: str = ""
    owner_header: str | None = None
    denied_status: int = Field(ge=400)


class Membership(Contract):
    label: str = Field(pattern=r"^[\w]{2,22}$")
    service: str
    catalog: Route | None = None
    collection: str = ""
    listing: Route
    listing_method: str = Field(default="GET", pattern="^(GET|POST)$")
    write: Route | None = None
    undo: Route | None = None
    param: Key | None = None
    fixed: dict[str, str] = Field(default_factory=dict)
    state: Key | None = None
    present: str | None = None
    absent: str | None = None
    listing_key: Key | None = None
    discovered: bool = False
    rows: Key = "records"
    page: Key = "page"
    size: Key = "size"


class Witness(Contract):
    label: str = Field(pattern=r"^[\w]{2,24}$")
    service: str
    path: Route
    field: Key
    identity: Key | None = None


class Family(Contract):
    """One exact namespace and a finite set of authorized discriminator values."""

    service: str
    listing_prefix: Route
    listing_method: str = Field(pattern="^(GET|POST)$")
    toggle: Route
    selector: Key | None = None
    fixed: dict[Key, str] = Field(default_factory=dict)
    members: dict[Key, str] = Field(max_length=10)
    queries: dict[Key, str] = Field(default_factory=dict, max_length=10)


class Discovery(Contract):
    streams: dict[str, Stream] = Field(default_factory=dict, max_length=12)
    sandbox: bool = False
    reads: dict[str, list[Route]] = Field(default_factory=dict, max_length=12)
    evidence: str | None = None


class Policy(Contract):
    discovery: Discovery | None = None
    project_id: int
    pack_slug: str
    version_id: str
    environment: str = Field(pattern="^test$")
    executors: list[int] = Field(min_length=1)
    services: dict[str, Service]
    auth: SessionSpec
    credentials_env: str = Field(pattern=r"^QA_JOURNEY_ACCOUNTS_[A-Z0-9_]+$")
    witnesses: list[Witness] = Field(default_factory=list, max_length=3)
    flows: list[Membership] = Field(default_factory=list, max_length=20)
    families: list[Family] = Field(default_factory=list, max_length=4)


def policy(scope, db) -> Policy | None:
    path = os.getenv("QA_AGENT_JOURNEY_POLICY")
    if not path or scope.environment != "test":
        return None
    try:
        policies = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        matches = [Policy.model_validate(p) for p in policies if all(p.get(k) == v for k, v in vars(scope).items())]
        if len(matches) > 1:
            invalid("存在重复的项目流程授权")
        if not matches:
            return None
        grant = matches[0]
        if any(f.discovered or f.listing_key for f in grant.flows):
            invalid("自动发现标记不可手动指定")
        if grant.families:
            from app.qa_agent.business.journey_graph import discover

            grant.flows.extend(discover(lookup(db, scope), grant))
        if (
            (not grant.flows and not grant.discovery)
            or len(grant.flows) > 20
            or len({f.label for f in grant.flows}) != len(grant.flows)
        ):
            invalid("没有匹配的流程或标签重复")
        return grant
    except (OSError, AttributeError, ValueError, TypeError):
        invalid("服务流程授权配置无效")


def _operation(docs, service, method, path):
    matches = [ep for ep in docs[service]["operations"] if ep["method"] == method and ep["path"] == path]
    if len(matches) != 1 or matches[0].get("quarantined") or "//" in path:
        invalid("服务操作缺失、重复或已隔离")
    return matches[0]


def resolve_flow(db, scope, pack, grant, flow):
    row = lookup(db, scope)
    auth = grant.auth
    if not row or not grant.services.get(row.primary_service):
        invalid("请先导入已授权的服务契约")
    docs = {d["name"]: d for d in row.documents if d["operations"]}
    env = pack.environments.get("test")
    if (
        not env
        or not env.api_url
        or env.is_production
        or env.api_url.rstrip("/") != grant.services[row.primary_service].base
    ):
        invalid("当前测试入口与服务授权不符")
    guard = build_guard_from_pack(pack, "test")
    prod = {normalize_origin(x) for x in pack.target_boundary.prod_origins}
    for name, service in grant.services.items():
        parts = urlsplit(service.base)
        if (
            name not in docs
            or service.digest != docs[name]["digest"]
            or not parts.hostname
            or parts.scheme != "https"
            or parts.username is not None
            or parts.query
            or parts.fragment
            or not re.fullmatch(r"[/\w-]*", parts.path)
            or normalize_origin(service.base) in prod
            or not guard.check_url(service.base)[0]
        ):
            invalid("服务契约、测试入口或环境授权发生变化")
    if env.api_pin_digest != api_pin_digest(scope.project_id, grant.services[row.primary_service].base):
        invalid("主入口网络绑定已变化")
    session_only = flow is None
    if session_only:
        # A discovery-only project can recheck its authenticated profile after logout.
        # This synthetic descriptor is never registered as a business action.
        if not grant.discovery or grant.flows:
            invalid("未授权的会话失效检查")
        flow = Membership(label="会话失效检查", service=auth.service, listing=auth.profile)
    if not {flow.service, auth.service} <= grant.services.keys():
        invalid("服务入口未授权")
    if flow.write:
        if not (flow.catalog and flow.undo and flow.param and flow.state) or (
            not flow.discovered and (not flow.present or not flow.absent or flow.present == flow.absent)
        ):
            invalid("缺少可逆操作或状态定义")
    elif not session_only and not (flow.discovered and flow.listing_key):
        invalid("查询缺少业务键")
    paths = [
        ("登录", auth.service, "POST", auth.login),
        ("身份", auth.service, "GET", auth.profile),
        ("候选", row.primary_service, "GET", flow.catalog),
        ("归属", flow.service, flow.listing_method, flow.listing),
        ("写入", flow.service, "POST", flow.write),
        ("恢复", flow.service, "POST", flow.undo),
        ("退出", auth.service, "POST", auth.logout),
    ]
    paths = [x for x in paths if x[3]]
    for witness in grant.witnesses:
        if witness.service not in grant.services or any(witness.label == p[0] for p in paths):
            invalid("关联服务未授权或名称重复")
        paths.append((witness.label, witness.service, "GET", witness.path))
    ops = {}
    sources = []
    for role, service, method, path in paths:
        op = _operation(docs, service, method, path)
        if (op["redline"] and role not in ("登录", "退出")) or not guard.check_url(grant.services[service].base + path)[
            0
        ]:
            invalid("操作超出测试入口边界")
        ops[role] = op
        sources.append(dict(name=role, channel="api", service=service, method=method, path=path))
    if flow.listing in (flow.write, flow.undo) or flow.param in flow.fixed:
        invalid("操作与补偿配置不完整")
    for role in ("写入", "恢复") if flow.write else ():
        keys = {p["name"] for p in ops[role]["params"] if p["in"] == "query"}
        required = {p["name"] for p in ops[role]["params"] if p["required"]}
        if not required <= {flow.param, *flow.fixed.keys()} <= keys:
            invalid("写入参数未在契约声明")
    if not session_only and not {flow.page, flow.size} <= {
        p["name"] for p in ops["归属"]["params"] if p["in"] == "query"
    }:
        invalid("未声明完整的列表分页参数")

    def fields(role, prefix):
        return {f["path"][len(prefix) :]: f["type"] for f in ops[role]["fields"] if f["path"].startswith(prefix)}

    for witness in grant.witnesses:
        meta = fields(witness.label, "")
        if witness.identity:
            if meta.get(witness.field) != "array" or meta.get(witness.field + "[]." + witness.identity) not in (
                "string",
                "integer",
            ):
                invalid("关联集合缺少可核对的业务键")
        elif meta.get(witness.field) != "boolean":
            invalid("关联服务状态不是可核对的布尔字段")
    right = fields("归属", "data." + flow.rows + "[].")
    pins = {n: api_pin_digest(scope.project_id, s.base) for n, s in grant.services.items()}
    basis = [
        vars(scope),
        grant.model_dump(exclude={"flows", "discovery"}, exclude_defaults=True),
        flow.model_dump(exclude_defaults=True),
        pins,
    ]
    if auth.owner not in fields("身份", "data."):
        invalid("缺少账号契约")
    if session_only:
        return dict(key=stable_digest(basis), sources=sources, pins=pins)
    if not flow.write:
        if right.get(flow.listing_key) not in ("string", "integer"):
            invalid("未找到可核对的业务键")
        return dict(
            key=stable_digest(basis),
            sources=sources,
            pairs=[],
            link=dict(identity=flow.listing_key),
            pins=pins,
            primary=row.primary_service,
            listing_key=flow.listing_key,
        )
    links = [
        item
        for item in row.links
        if item["root"] == flow.catalog
        and item["identity"] == item["foreign"]
        and not item.get("suspended")
        and (not flow.collection or flow.collection == item["rows"])
    ]
    if len(links) != 1:
        invalid("缺少唯一且已实测的列表到详情归属关系")
    link = links[0]
    if dependency_digest(db, scope, pack, Definition.model_validate(link["definition"])) != link["digest"]:
        invalid("已学关系依赖变化，请重新采样")
    sources.insert(3, dict(name="详情", channel="api", method="GET", service=row.primary_service, path=link["lookup"]))

    left = fields("候选", link["rows"] + "[].")
    identity = link["identity"]
    if left.get(identity) not in ("integer", "string") or right.get(flow.listing_key or identity) != left[identity]:
        invalid("归属列表未声明相同类型的业务键")
    if auth.owner not in fields("身份", "data.") or any(
        flow.state not in fields(role, "data.") for role in ("写入", "恢复")
    ):
        invalid("缺少身份或状态契约")
    # Join only descriptive fields that already survived independent detail checks.
    comparable = link["fields"][: link["active"]] if link.get("disputed") else link["fields"]
    pairs = [
        p for p in comparable if left.get(p["reference"][5:]) == "string" and right.get(p["reference"][5:]) == "string"
    ]
    # Keep pre-discovery policy keys stable for existing projects.
    if not grant.families:
        basis = [
            vars(scope),
            grant.model_dump(exclude={"flows", "families", "discovery"}),
            flow.model_dump(exclude={"listing_key", "discovered"}),
            link["id"],
            link["digest"],
            pins,
            pairs,
        ]
    else:
        basis.extend([link["id"], link["digest"], pairs])
    return dict(
        key=stable_digest(basis),
        sources=sources,
        pairs=pairs,
        link=link,
        pins=pins,
        primary=row.primary_service,
        listing_key=flow.listing_key or identity,
    )


def history(db, scope, key):
    records = db.scalars(
        select(Signal.payload_json)
        .filter_by(project_id=scope.project_id, version_id=scope.version_id, item_type="journey")
        .where(Signal.payload_json["relation"].as_string() == key)
        .order_by(Signal.applied_at, Signal.id)
    )
    events = list(records)
    successful = [e for e in events if e["status"] == "PASS" and e.get("subject")]
    distinct = {e["subject"] for e in successful}
    conflicted = {f for e in events for f in e.get("differences", [])}
    fields = {f for e in successful for f in e["matches"]}
    active = sorted(
        f
        for f in fields
        if len({e["subject"] for e in successful if f in e["matches"]}) >= 2
        and len({e["matches"][f] for e in successful if f in e["matches"]}) >= 2
        and (f not in conflicted or any(f in e.get("active", []) for e in events))
    )
    # A successful write already proves the actor-only delta and complete restoration.
    # Re-test that isolation after switching principals once two independent keys corroborate it.
    machine = learned_machine(successful)
    if any(e.get("drift") for e in events):
        machine.update(conflict=True, signals=[], neighbors={})
    books = [event["book"] for event in events if event.get("book") and event["status"] == "PASS"]
    return dict(
        book_path=books[0] if len(books) >= 2 and all(v == books[0] for v in books) else [],
        **reduce_history(events),
        traces={e["subject"]: e["path"] for e in successful if e.get("path")} if not machine["conflict"] else {},
        machine=machine,
        reads=sum(1 for e in events if e.get("observed") and e["status"] == "PASS"),
        last_code=events[-1].get("business_code") if events else None,
        support=len(distinct),
        ownership=len(distinct) >= 2,
        active=active,
        conflicts=sorted(conflicted),
        subjects=distinct,
    )


def describe(db, scope, pack):
    try:
        grant = policy(scope, db)
        if not grant:
            return []
        result = []
        for flow in grant.flows:
            try:
                spec = resolve_flow(db, scope, pack, grant, flow)
                state = history(db, scope, spec["key"])
                result.append(
                    dict(
                        label=flow.label,
                        services=list(grant.services),
                        catalog=flow.catalog,
                        listing=flow.listing,
                        discovered=flow.discovered,
                        query_only=not flow.write,
                        last_code=state["last_code"],
                        listing_key=spec["listing_key"],
                        transitions=state["machine"]["samples"],
                        confirmed=bool(state["machine"]["signals"]),
                        drift=state["machine"]["conflict"],
                        neighbors=list(state["machine"]["neighbors"]),
                        witnesses=[w.label for w in grant.witnesses],
                        candidates=[p["reference"][5:] for p in spec["pairs"]],
                        active=state["active"],
                        support=state["support"],
                        ownership=state["ownership"],
                        conflicts=state["conflicts"],
                    )
                )
            except APIException as exc:
                result.append(dict(label=flow.label, issue=exc.msg))
        return result
    except APIException as exc:
        return [dict(label="跨服务流程", issue=exc.msg)]
    except ValueError:
        return [dict(label="跨服务流程", issue="授权配置不可用")]


def _normalize_request(query: str, flows: list[Membership]) -> str:
    # Translate a verb followed by a known object into its authorized label.
    for flow in flows:
        match = re.fullmatch(r"(.{2,14})(收藏|关注|订阅)", flow.label)
        if not match:
            continue
        noun, verb = map(re.escape, match.groups())
        pattern = rf"(?<!取消){verb}(?:一个|一支|一条|一个新的|新的|另一个)?{noun}"
        if re.search(pattern, query):
            query = re.sub(pattern, "添加" + flow.label, query)
            query = query.replace("取消" + match[2], "回滚")
    return query


def decide_journey(db, scope, pack, query, context, targets):
    follow = bool(context.get("parent_run_id") and str(context.get("rule_key", "")).startswith("journey_"))
    if not follow and not re.search(
        "交易沙箱|知识图谱|状态机|跨服务|鉴权流程|回滚|恢复原状|只读|只查|复盘|收藏|关注|订阅", query
    ):
        return None
    try:
        grant = policy(scope, db)
        if not grant:
            return {"error": "当前项目版本尚未绑定跨服务测试授权"} if re.search("交易沙箱|跨服务", query) else None
        original = query
        query = _normalize_request(query, grant.flows)
        if (
            not follow
            and not any(w.label in query for w in grant.witnesses)
            and not re.search("交易沙箱|知识图谱|状态机|跨服务|只读|只查|复盘", query)
            and not any(f.label in query for f in grant.flows)
        ):
            return None
        if targets and targets != ["desktop_chromium"]:
            invalid("服务流程只支持 API 核对，其他终端需要独立证据")
        from app.qa_agent.business.library import attach
        from app.qa_agent.business.journey_graph import choose_pair

        pack = attach(db, scope, pack)
        if "交易沙箱" in original or (follow and context["rule_key"].startswith("journey_sandbox:")):
            from app.qa_agent.business.transaction_book import sandbox_plan
            from app.qa_agent.business.process_graph import evidence

            if not grant.discovery or not grant.discovery.sandbox:
                invalid("本项目未启用隔离交易沙箱")
            return sandbox_plan(db, scope, grant, pack, evidence(grant, lookup(db, scope), scope), original, context)
        found = [f for f in grant.flows if f.label in query]
        automatic = "自动选择两个关联流程" in query and "知识图谱" in query
        if automatic:
            if found:
                invalid("自动选择与指定流程不能混用")
            found = choose_pair(db, scope, pack, grant)
            query = query.replace("自动选择两个关联流程", "依次")
        if not found or "复盘" in original:
            from app.qa_agent.business.journey_graph import observation_plan

            if grant.discovery and (
                re.search("只读|只查|复盘", query) or str(context.get("rule_key", "")).startswith("journey_read:")
            ):
                from app.qa_agent.business.discovery import discover_plan

                decision = discover_plan(db, scope, pack, grant, original, context)
                if decision:
                    return decision
                if "复盘" in query or "关联流程" in query:
                    invalid("未找到可验证的关联流程或日志轨迹")
            watch = observation_plan(db, scope, pack, grant, query, context)
            if watch:
                return watch
            if not follow and not re.search("知识图谱|状态机|跨服务", query):
                return None
        if not found and follow and re.search("上次|上一个|再测|再查|换一个", query):
            names = context["rule_key"].removeprefix("journey_").split("+")
            found = [f for label in names for f in grant.flows if f.label == label]
            if len(found) != len(names):
                invalid("原计划授权已变化")
        elif not automatic:
            found.sort(key=lambda f: query.index(f.label))
            if len(found) > 1 and not re.search("依次|分别|组合测试|先.+再", query):
                invalid("多个流程请明确指定依次执行")
        if not 1 <= len(found) <= 3 or len({x.label for x in found}) != len(found):
            invalid("请指定一至三个不同的已授权流程")
        writing = bool(re.search("写入|新增|添加", query))
        if writing and (
            not re.search("回滚|恢复原状", query) or re.search("只读|不要|无需|不回滚|禁止|跳过|保留", query)
        ):
            invalid("写入必须明确要求回滚或恢复原状")
        if not writing and not re.search("只读|查询|再查", query):
            invalid("请明确要求只读查询，或写入并回滚")
        expect_success = "预期业务成功" in query
        if writing and expect_success:
            invalid("请将鉴权读取成功断言与写入分开验证")
        with_log = "结合失败日志" in query
        if with_log and writing:
            invalid("失败日志只能用于只读复查")
        text = query.replace("预期业务成功", "").replace("结合失败日志", "")
        for item in found:
            if text.count(item.label) > 1:
                invalid("请勿在同一计划中重复操作同一集合")
            text = text.replace(item.label, "")
        if writing and len({(item.service, item.listing) for item in found}) != len(found):
            invalid("不能将同一集合视作两个独立流程")
        if writing and (any(not item.write for item in found) or "查询" in query):
            invalid("缺少可验证的写入权限或混合了查询与写入")
        if not writing and re.search("状态机|回滚|恢复原状|交叉核对", query):
            invalid("此要求需要明确授权写入与回滚")
        ids = re.findall(r"编号\s*[:：]?\s*(" + SUBJECT + r")", text)
        if len(ids) > 1 or (ids and len(found) > 1) or (not ids and "编号" in text):
            invalid("每次仅可指定一个对象")
        if ids:
            text = text.replace(ids[0], "", 1)
        if writing and re.search("上次|上一个", query) and not ids:
            invalid("请明确提供编号或换一个对象")
        for witness in grant.witnesses:
            text = text.replace(witness.label, "")
        entries = {f.label: f for f in grant.flows}
        nodes = []
        sources = []
        edges = []
        for flow in found:
            spec = resolve_flow(db, scope, pack, grant, flow)
            state = history(db, scope, spec["key"])
            machine = state["machine"]
            if writing and machine["conflict"]:
                invalid("实测状态转换存在冲突，请复核流程")
            peers = {}
            if writing:
                for other in found:
                    if other != flow:
                        peers[other.label] = resolve_flow(db, scope, pack, grant, other)["key"]
                for name, key in machine["neighbors"].items():
                    if name in entries and resolve_flow(db, scope, pack, grant, entries[name])["key"] == key:
                        peers[name] = key
            nodes.append(
                dict(
                    label=flow.label,
                    key=spec["key"],
                    active=state["active"],
                    ownership=state["ownership"],
                    support=state["support"],
                    signals=machine["signals"] if writing else [],
                    neighbors=peers,
                    recovery=bool(not writing and state["recovery"]),
                )
            )
            if with_log:
                from app.qa_agent.business.live_logs import match

                prior = state["latest"]
                if (
                    not prior
                    or prior["route"] != [flow.service, flow.listing_method, flow.listing]
                    or not (errors := match(grant, prior))
                ):
                    invalid("原失败请求暂无匹配日志，未用历史同类异常替代")
                nodes[-1]["log_errors"] = errors
                nodes[-1]["log_key"] = prior["correlation"]
            for item in spec["sources"]:
                if writing or item["name"] not in ("写入", "恢复", "候选", "详情"):
                    sources.append(dict(item, name=flow.label + " · " + item["name"]))
            for name in peers:
                other = entries[name]
                sources.append(
                    dict(
                        name=name + " · 隔离回读",
                        service=other.service,
                        channel="api",
                        method=other.listing_method,
                        path=other.listing,
                    )
                )
            if flow.write:
                edges.append(spec["link"]["id"])
            edges.extend([spec["key"], *peers.values()])
        if writing and all(n["ownership"] for n in nodes):
            text = text.replace("切换账号后的归属", "").replace("切换账号后仍然可见", "")
        if writing and all(n["neighbors"] for n in nodes):
            text = text.replace("交叉核对", "")
        if not writing and "从未收藏到已收藏再恢复" in query:
            invalid("状态验证必须写入并恢复")
        if writing and all(n["signals"] for n in nodes):
            text = text.replace("复用已学状态机", "")
        for word, field in (("英文名", "name_en"), ("名称", "name")):
            if writing and all(field in n["active"] for n in nodes):
                text = text.replace(word, "")
        text = re.sub(
            "知识图谱|生成多步骤测试计划|多步骤|按项目|根据|依次|分别|组合测试|先|学习状态机|验证状态机|从未收藏到已收藏再恢复",
            "",
            text,
        )
        rest = re.sub(
            r"跨服务|鉴权流程|身份|账号隔离|隔离|登录|退出|权限|鉴权|完整流程|业务流程|保持不变|不变|是否|"
            r"只读|复查|查询|再查|上次|上一个|换一个|另一个|对象|随机|自动|选择|编号|写入|新增|添加|回滚|恢复原状|"
            r"仅自己可见|另一个账号看不到|其他账号不可见|自己能看到|然后|最后|重新|再测|验证|测试|核对|检查|执行|请|帮我|流程|状态|列表|持久化|一致性|一致|并且|并|和|与|后|再|的|[，。、\s：:]",
            "",
            text,
        )
        if rest:
            invalid("包含未绑定要求，未执行服务请求")
        selected = ids[0] if ids else ""
        steps = compile_steps(nodes, writing, grant.witnesses)
        selection = "优先复用已验证的双向隔离关系，再选择样本较少且共享同一可逆操作的流程" if automatic else ""
        if expect_success:
            for step in steps:
                if step["action"] == "读取完整集合":
                    step["action"] = "断言归属查询业务成功并核验完整集合"
        if grant.discovery and grant.discovery.evidence and not writing:
            from app.qa_agent.business.process_graph import evidence

            graph = evidence(grant, lookup(db, scope), scope)
            for node, flow in zip(nodes, found, strict=True):
                node["faults"] = {
                    code: error
                    for (route, code), error in graph["faults"].items()
                    if route == (flow.service, flow.listing_method, flow.listing)
                }
        label = "+".join(f.label for f in found)
        plan = dict(
            origin="journey",
            label=label,
            write=writing,
            subject=selected,
            instruction=original,
            scope=vars(scope),
            nodes=nodes,
            steps=steps,
            selection=selection,
            expect_success=expect_success,
        )
        binding = dict(
            origin="journey",
            rule_key="journey_" + label,
            title=label + "跨服务" + ("写入与回滚" if writing else "只读核对"),
            subject=selected or ("自动选择未使用的对象" if writing else "登录账号"),
            identity=spec["listing_key"],
            sources=sources,
            checks=[],
            edge_ids=list(dict.fromkeys(edges)),
            digest=stable_digest(plan),
            missing=[],
            active=sorted(set.intersection(*(set(n["active"]) for n in nodes))),
            support=min(n["support"] for n in nodes),
            ownership=all(n["ownership"] for n in nodes),
            write=writing,
            steps=steps,
            selection=selection,
            relations=[n["key"] for n in nodes],
        )
        return {"plan": plan, "business_binding": binding}
    except (APIException, ValueError) as exc:
        return {"error": exc.msg if isinstance(exc, APIException) else "服务配置无效"}


def record(db, scope, run_id, binding, result):
    if result.get("plan_digest") != binding["digest"] or not result.get("journey"):
        return []
    facts = result.get("journeys") or [result["journey"]]
    if [fact["relation"] for fact in facts] != binding.get("relations") or len({e["relation"] for e in facts}) != len(
        facts
    ):
        return []
    if db.scalar(select(Signal.id).filter_by(project_id=scope.project_id, session_id=run_id, item_type="journey")):
        return []
    events = []
    for fact in facts:
        db.add(
            Signal(
                project_id=scope.project_id,
                version_id=scope.version_id,
                session_id=run_id,
                item_type="journey",
                title=binding["title"],
                payload_json=fact,
                applied_by="aiqe",
            )
        )
        db.flush()
        state = history(db, scope, fact["relation"])
        title = (
            fact["label"] + " · 实测归属已累计 " + str(state["support"]) + " 个独立对象"
            if fact["subject"]
            else fact["label"] + " · 鉴权读取"
        )
        if fact.get("book"):
            title = f"{fact['label']} · 已通过 {state['reads']} 轮隔离事务检查"
            if state["book_path"]:
                title += "，后续比对状态路径并增加幂等重放"
        elif fact.get("patterns"):
            title += f"，完成 {state['reads']} 轮只读核对"
            if state["patterns"]:
                title += "，后续复用响应结构并增加一次回读"
        elif fact.get("observed") and not fact.get("read_scope"):
            title += f"，已完成 {state['reads']} 轮稳定性核对"
            if state["reads"] >= 2:
                title += "，后续增加身份复核后再次取证"
        if state["ownership"]:
            title += "，后续写入增加跨账号切换复查"
        if state["active"]:
            title += "，后续自动核对 " + "、".join(state["active"])
        if state["machine"]["signals"]:
            title += "，已学习未加入 → 已加入 → 已恢复"
        if state["machine"]["neighbors"]:
            title += "，后续同时复查" + "、".join(state["machine"]["neighbors"])
        if fact["status"] != "PASS":
            title = "本次未通过，未增加正向样本。" + title
        if state["previous"]:
            title += " · 已暂停旧结构，需两轮独立复验"
        elif state["revision"]:
            title += f" · 已校正响应结构 {state['revision']} 次"
        if state["recovery"]:
            title += " · 已启用身份对照，连续两轮恢复后解除"
        events.append({"kind": "verified" if fact["status"] == "PASS" else "drift", "title": title})
    return events
