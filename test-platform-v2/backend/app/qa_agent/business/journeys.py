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
    catalog: Route
    collection: str = ""
    listing: Route
    listing_method: str = Field(default="GET", pattern="^(GET|POST)$")
    write: Route
    undo: Route
    param: Key
    fixed: dict[str, str] = Field(default_factory=dict)
    state: Key
    present: str
    absent: str
    rows: Key = "records"
    page: Key = "page"
    size: Key = "size"


class Witness(Contract):
    label: str = Field(pattern=r"^[\w]{2,24}$")
    service: str
    path: Route
    field: Key
    identity: Key | None = None


class Policy(Contract):
    project_id: int
    pack_slug: str
    version_id: str
    environment: str = Field(pattern="^test$")
    executors: list[int] = Field(min_length=1)
    services: dict[str, Service]
    auth: SessionSpec
    credentials_env: str = Field(pattern=r"^QA_JOURNEY_ACCOUNTS_[A-Z0-9_]+$")
    witnesses: list[Witness] = Field(default_factory=list, max_length=3)
    flows: list[Membership] = Field(min_length=1, max_length=20)


def policy(scope) -> Policy | None:
    path = os.getenv("QA_AGENT_JOURNEY_POLICY")
    if not path or scope.environment != "test":
        return None
    try:
        policies = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        matches = [Policy.model_validate(p) for p in policies if all(p.get(k) == v for k, v in vars(scope).items())]
        if len(matches) > 1:
            invalid("存在重复的项目流程授权")
        return matches[0] if matches else None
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
    if not {flow.service, auth.service} <= grant.services.keys():
        invalid("服务入口未授权")
    paths = [
        ("登录", auth.service, "POST", auth.login),
        ("身份", auth.service, "GET", auth.profile),
        ("候选", row.primary_service, "GET", flow.catalog),
        ("归属", flow.service, flow.listing_method, flow.listing),
        ("写入", flow.service, "POST", flow.write),
        ("恢复", flow.service, "POST", flow.undo),
        ("退出", auth.service, "POST", auth.logout),
    ]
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
    if flow.listing in (flow.write, flow.undo) or flow.present == flow.absent or flow.param in flow.fixed:
        invalid("操作与补偿配置不完整")
    for role in ("写入", "恢复"):
        keys = {p["name"] for p in ops[role]["params"] if p["in"] == "query"}
        required = {p["name"] for p in ops[role]["params"] if p["required"]}
        if not required <= {flow.param, *flow.fixed.keys()} <= keys:
            invalid("写入参数未在契约声明")
    if not {flow.page, flow.size} <= {p["name"] for p in ops["归属"]["params"] if p["in"] == "query"}:
        invalid("未声明完整的列表分页参数")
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
    left = fields("候选", link["rows"] + "[].")
    right = fields("归属", "data." + flow.rows + "[].")
    identity = link["identity"]
    if left.get(identity) not in ("integer", "string") or right.get(identity) != left[identity]:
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
    pins = {n: api_pin_digest(scope.project_id, s.base) for n, s in grant.services.items()}
    fingerprint = stable_digest(
        [vars(scope), grant.model_dump(exclude={"flows"}), flow.model_dump(), link["id"], link["digest"], pins, pairs]
    )
    return dict(key=fingerprint, sources=sources, pairs=pairs, link=link, pins=pins, primary=row.primary_service)


def history(db, scope, key):
    records = db.scalars(
        select(Signal.payload_json)
        .filter_by(project_id=scope.project_id, version_id=scope.version_id, item_type="journey")
        .where(Signal.payload_json["relation"].as_string() == key)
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
    return dict(
        support=len(distinct),
        ownership=len(distinct) >= 2,
        active=active,
        conflicts=sorted(conflicted),
        subjects=distinct,
    )


def describe(db, scope, pack):
    try:
        grant = policy(scope)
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
    except (APIException, ValueError):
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
    if not follow and not re.search("跨服务|鉴权流程|回滚|恢复原状|只读查询|收藏|关注|订阅", query):
        return None
    try:
        grant = policy(scope)
        if not grant:
            return {"error": "当前项目版本尚未绑定跨服务测试授权"} if "跨服务" in query else None
        original = query
        query = _normalize_request(query, grant.flows)
        if not follow and "跨服务" not in query and not any(f.label in query for f in grant.flows):
            return None
        if targets and targets != ["desktop_chromium"]:
            invalid("服务流程只支持 API 核对，其他终端需要独立证据")
        found = [f for f in grant.flows if f.label in query]
        if not found and follow and re.search("上次|上一个|再测|再查|换一个", query):
            found = [f for f in grant.flows if "journey_" + f.label == context["rule_key"]]
        if len(found) != 1:
            invalid("请指定一个已授权的跨服务流程")
        flow = found[0]
        from app.qa_agent.business.library import attach

        pack = attach(db, scope, pack)
        spec = resolve_flow(db, scope, pack, grant, flow)
        state = history(db, scope, spec["key"])
        writing = bool(re.search("写入|新增|添加", query))
        if writing and (
            not re.search("回滚|恢复原状", query) or re.search("只读|不要|无需|不回滚|禁止|跳过|保留", query)
        ):
            invalid("写入必须明确要求回滚或恢复原状")
        if not writing and not re.search("只读|查询|再查", query):
            invalid("请明确要求只读查询，或写入并回滚")
        text = query.replace(flow.label, "")
        ids = re.findall(r"编号\s*[:：]?\s*(" + SUBJECT + r")", text)
        if len(ids) > 1:
            invalid("每次仅可指定一个对象")
        if ids:
            text = text.replace(ids[0], "", 1)
        if writing and re.search("上次|上一个", query) and not ids:
            invalid("请明确提供编号或换一个对象")
        for witness in grant.witnesses:
            text = text.replace(witness.label, "")
        if writing and state["ownership"]:
            text = text.replace("切换账号后的归属", "").replace("切换账号后仍然可见", "")
        for word, field in (("英文名", "name_en"), ("名称", "name")):
            if word in text and writing and field in state["active"]:
                text = text.replace(word, "")
        rest = re.sub(
            r"跨服务|鉴权流程|身份|账号隔离|隔离|登录|退出|权限|鉴权|完整流程|业务流程|保持不变|不变|是否|"
            r"只读|查询|再查|上次|上一个|换一个|另一个|对象|随机|自动|选择|编号|写入|新增|添加|回滚|恢复原状|"
            r"仅自己可见|另一个账号看不到|其他账号不可见|自己能看到|然后|最后|重新|再测|验证|测试|核对|检查|执行|请|帮我|流程|状态|列表|持久化|一致性|一致|并且|并|和|与|后|再|的|[，。、\s：:]",
            "",
            text,
        )
        if rest:
            invalid("包含未绑定要求，未执行服务请求")
        selected = ids[0] if ids else ""
        plan = dict(
            origin="journey",
            key=spec["key"],
            label=flow.label,
            write=writing,
            subject=selected,
            active=state["active"],
            support=state["support"],
            ownership=state["ownership"],
            instruction=original,
            scope=vars(scope),
        )
        binding = dict(
            origin="journey",
            rule_key="journey_" + flow.label,
            title=flow.label + "跨服务" + ("写入与回滚" if writing else "只读核对"),
            subject=selected or ("自动选择未使用的对象" if writing else "登录账号"),
            identity=spec["link"]["identity"],
            sources=[s for s in spec["sources"] if writing or s["name"] not in ("写入", "恢复", "候选", "详情")],
            checks=[],
            edge_ids=[spec["link"]["id"], spec["key"]],
            digest=stable_digest(plan),
            missing=[],
            active=state["active"],
            support=state["support"],
            ownership=state["ownership"],
            write=writing,
        )
        return {"plan": plan, "business_binding": binding}
    except (APIException, ValueError) as exc:
        return {"error": exc.msg if isinstance(exc, APIException) else "服务配置无效"}


def record(db, scope, run_id, binding, result):
    if result.get("plan_digest") != binding["digest"] or not result.get("journey"):
        return []
    fact = result["journey"]
    if db.scalar(select(Signal.id).filter_by(project_id=scope.project_id, session_id=run_id, item_type="journey")):
        return []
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
    title = "实测归属已累计 " + str(state["support"]) + " 个独立对象"
    if state["ownership"]:
        title += "，后续写入增加跨账号切换复查"
    if state["active"]:
        title += "，后续自动核对 " + "、".join(state["active"])
    if fact["status"] != "PASS":
        title = "本次未通过，未增加正向样本。" + title
    return [{"kind": "verified" if fact["status"] == "PASS" else "drift", "title": title}]
