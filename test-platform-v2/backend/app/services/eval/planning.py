"""Resolve natural-language requirements to supported evidence sources before approval."""

from __future__ import annotations

import re
from typing import Any

from app.services.eval.mobile_h5 import CLIENTS, _context

CHANNELS = ["api", "desktop_chromium", *CLIENTS]
RISK = re.compile(r"权限|会员|未登录|越权|隐私|禁止|隔离|跨站|串[栏台]|支付|充值|删除|泄露|资金|不得|只能|鉴权")
STAGES = {
    "initial": ("contract", "直达足球资讯仅显示足球稿"),
    "switched": ("state_machine", "切至篮球后与篮球列表一致"),
    "returned": ("compatibility_blast", "切回足球后恢复分类列表"),
    "titles": ("client_ux", "各阶段标题完整且无占位文案"),
}


def priority(text: str) -> str:
    return "P0" if RISK.search(text) else "P1"


def targets(text: str, requested: list[str] | None) -> list[str]:
    result = list(requested or CHANNELS)
    for channel, pattern in zip(
        CHANNELS, (r"接口|\bapi\b", r"web|桌面|网页|\bpc\b", r"android|安卓", r"ios|iphone|苹果"), strict=True
    ):
        if re.search(pattern + "|四端", text, re.I):
            result.append(channel)
    return list(dict.fromkeys(result))


def news_plan(
    pack_slug: str, text: str, clients: list[str], *, expand: bool = False
) -> tuple[list[dict], list[dict], list[str]] | None:
    from app.core.target_env import is_primary_pack

    if not is_primary_pack(pack_slug) or not re.search("资讯|新闻|/q/news", text):
        return None
    if not re.search("足球", text) or not re.search("英文|英语|English", text, re.I):
        return None
    if not re.search("默认|首屏|直达|初始|首次", text):
        return None
    _, env, site = _context(pack_slug)
    questions = []
    if re.search(
        r"默认(?:展示|显示|为|选中)?篮球|多语|中文|阿语|西语|印尼|非英文|非英语|原生|其他站|跨站|生产|多站|(?<!不)允许.{0,3}占位|不切换",
        text,
    ):
        questions.append("请确认目标站点、语言、初始球类和切换规则，当前自动核验仅支持 Test5 英语站足球首屏")
    if any(c not in CHANNELS for c in clients):
        questions.append("指定的客户端尚未接入此核验")
    # Unsupported clauses must survive alongside the supported ones.
    from app.services.eval.requirements import partition

    conditions, extra = partition(text)
    for rule in conditions:
        if rule["client"] and rule["client"] not in clients:
            extra.append(rule["source"])
    if "篮球" in text and not re.search(r"切.{0,8}篮球|篮球.{0,4}切换", text):
        questions.append("请确认篮球是切换目标还是需排除的数据")
    stages = ["initial"]
    if "篮球" in text and re.search(r"切.{0,8}篮球|篮球.{0,4}切换", text):
        stages.append("switched")
    if re.search(r"切回|返回足球|再切|恢复", text):
        stages = ["initial", "switched", "returned"]
    if expand and not questions:
        stages = ["initial", "switched", "returned"]
    forbid_placeholder = bool(
        re.search(
            r"(?:不得|不能|不可|禁止|无|没有|不应|不允许|杜绝|避免|去除|不含|排除|清理)[^，。；]{0,14}(?:占位|this is title)|占位(?:符|标题|文案)?(?:不得|禁止|不能)",
            text,
            re.I,
        )
    )
    if expand or re.search("占位|标题|this is title", text, re.I):
        stages.append("titles")
    if questions:
        extra.append(text)
    acs: list[dict] = []
    items: list[dict] = []
    for stage in stages:
        dim, title = STAGES[stage]
        if stage == "titles" and not forbid_placeholder:
            title = "各阶段同一稿件标题完整且与接口一致"
        ac = f"AC-{len(acs) + 1}"
        acs.append({"id": ac, "text": title, "phase": stage})
        checks = [
            "sport_isolation",
            "site_isolation",
            "locale_consistency",
            "list_order_equals",
            "cross_client_consistency",
        ]
        if stage == "returned":
            checks.extend(["readback_consistent", "state_transition_valid"])
        if stage == "titles":
            checks = ["cross_client_consistency"]
            if forbid_placeholder:
                checks.insert(0, "no_placeholder_content")
        items.append(
            dict(
                dimension=dim,
                priority="P0",
                is_hard_gate=True,
                title=title,
                source_trace={"ac_ref": ac},
                preconditions="Test5 英语站，公开只读列表。手机解锁，Safari 前台为目标站或空白页",
                target_clients=list(dict.fromkeys(["api", *[c for c in clients if c in CHANNELS]])),
                execution_mode="news_evidence",
                executable_spec=dict(
                    url=env.web_url.rstrip("/") + "/q/news",
                    node=site.node,
                    api_url=env.api_url,
                    locale="en",
                    stage=stage,
                    stages=stages,
                    forbid_placeholder=forbid_placeholder,
                ),
                oracle={"expected": title, "checks": checks},
            )
        )
    for rule in conditions:
        matches = [
            i
            for i in items
            if i["executable_spec"]["stage"] in ("initial", "switched", "returned")
            and (
                not rule["sport"]
                or rule["sport"] == ("basketball" if i["executable_spec"]["stage"] == "switched" else "football")
            )
            and (not rule["client"] or rule["client"] in i["target_clients"])
        ]
        if not matches:
            extra.append(rule["source"])
            continue
        ac = f"AC-{len(acs) + 1}"
        acs.append({"id": ac, "text": rule["source"]})
        for item in matches:
            trace = item["source_trace"]
            prior = trace["ac_ref"]
            trace["ac_ref"] = [*(prior if isinstance(prior, list) else [prior]), ac]
            item["executable_spec"].setdefault("conditions", []).append(rule)
            item["oracle"]["expected"] += "；" + rule["source"]
    for condition in dict.fromkeys(extra):
        ac = f"AC-{len(acs) + 1}"
        acs.append({"id": ac, "text": condition})
        items.append(
            dict(
                dimension="contract",
                priority=priority(condition),
                is_hard_gate=True,
                title=condition[:180],
                source_trace={"ac_ref": ac},
                preconditions="有额外业务条件，须明确依据并逐端人工核验",
                target_clients=clients,
                execution_mode="manual_only",
                executable_spec={"instruction": condition},
                oracle={"expected": condition, "checks": []},
            )
        )
        questions.append("需补充核验依据：" + condition[:120])
    return acs, items, questions


def normalize(items: list[dict[str, Any]], acs: list[dict], clients: list[str], questions: list[str]) -> None:
    """Never let an LLM claim an unbound collector, downgrade a risk or remove a requested target."""
    criteria = {a["id"]: a["text"] for a in acs}
    needs_review = False
    for item in items:
        trace = item["source_trace"]
        source = criteria.get(str(trace.get("ac_ref")), "")
        if item["dimension"] == "contract" and priority(source) == "P0":
            item.update(priority="P0", is_hard_gate=True)
        item["target_clients"] = list(
            dict.fromkeys([*clients, *[c for c in item["target_clients"] if isinstance(c, str) and c in CHANNELS]])
        )
        # Browser UX facts can only prove explicit UX criteria, not arbitrary product behavior.
        if (
            item["dimension"] == "client_ux"
            and item["execution_mode"] == "mobile_probe"
            and item["executable_spec"].get("url")
        ):
            requested = [c for c in clients if c != "api"]
            if requested and re.search(r"首页|主页", "".join(criteria.values())) and not trace.get("model"):
                item["target_clients"] = requested
                item["title"] = "首页布局、破图和无效 iframe"
                item["executable_spec"] = {"url": item["executable_spec"]["url"].rstrip("/") + "/"}
                continue
        # A model's free-form predicates have no bound business object or data source.
        # Retain the intent as a review task instead of dispatching it as an automatic success.
        needs_review = True
        if item["execution_mode"] != "manual_only":
            proposed = item["oracle"].get("checks", [])
            item["oracle"]["proposed_checks"] = proposed
            item["oracle"]["checks"] = []
            item["execution_mode"] = "manual_only"
            item["executable_spec"] = {
                "instruction": item["executable_spec"].get("instruction", item["title"]),
                "review_reason": "业务对象或采集器未绑定",
            }
    if needs_review:
        questions.append("未绑定业务对象和采集器的条目已标为人工核验，不能用页面健康检查替代业务结论")
