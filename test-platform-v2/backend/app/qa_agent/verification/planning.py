"""Resolve business conditions before selecting suites. No model can expand execution scope."""

from __future__ import annotations

import re
from typing import Any

from app.qa_agent.risk_policy import compute_effective_risk
from app.qa_agent.schema import ProjectPackConfig, StepSpec, SuiteSpec
from app.qa_agent.verification.news import site_aliases, site_map
from app.qa_agent.verification.retrieval import contains, rule_hits
from app.qa_agent.verification.sources import APP_CLIENTS, CHAT_FIELDS, WEB_CLIENTS

FLOW_RULES = {
    "cross-end-sync": ("CT-NEWS", "news_visibility"),
    "chat-recall-reconnect": ("CT-CHAT-RECALL", "chat_recall"),
    "halftime-ad-recovery": ("CT-ADS-HALF", "halftime_recovery"),
}
ID_FIELDS = (
    *("app_" + field for field in CHAT_FIELDS),
    "news_id",
    "news_record_id",
    "room_id",
    "message_id",
    "event_id",
    "chat_event_id",
    "ad_event_id",
    "control_room_id",
    "control_message_id",
    "match_id",
    "phase",
    "slot_id",
    "activity_id",
    "activity_version",
    "stream_id",
    "form_key",
    "config_version",
    "channel",
    "locale",
    "user_alias",
    "trace_id",
    "service",
    "site",
    "node",
)
TARGET_FIELDS = {*ID_FIELDS, "sites", "sport", "sportType", "sports", "clients", "sources", "news_variant_refs"}


def step_inputs(step: StepSpec) -> set[str]:
    values = set(re.findall(r"\$\{vars\.([a-zA-Z0-9_-]+)\}", step.model_dump_json()))
    if step.patrol_config:
        for mapping in step.patrol_config.field_mappings:
            values.update(str(mapping[k]) for k in ("left", "right") if mapping.get(k))
    return values


def dependency_steps(suite: SuiteSpec, targets: set[str]) -> list[StepSpec]:
    """Close over explicit dependencies and inputs of existing declarative steps, in source order."""
    needed = set(targets)
    if not needed or not needed.issubset({s.id for s in suite.steps}):
        raise ValueError("步骤已变化，请重新规划")
    variables: set[str] = set()
    for step in reversed(suite.steps):
        if step.id in needed or variables.intersection(step.extract):
            needed.add(step.id)
            needed.update(step.depends_on)
            variables.difference_update(step.extract)
            variables.update(step_inputs(step))
    return [s for s in suite.steps if s.id in needed or (s.kind == "resolve" and variables)]


def outside_product(text: str) -> bool:
    return bool(
        re.search(
            r"财经资讯|财经新闻|时事新闻|新闻联播|新闻稿撰写|酒店订单|机票预订|天气预报|股票行情|"
            r"外卖订单|物流配送|公司招聘|招聘信息|网购订单|商城订单|汽车资讯|房产资讯|科技资讯",
            text,
        )
    )


def _parameters(pack: ProjectPackConfig, instruction: str) -> dict[str, Any]:
    params: dict[str, Any] = {}
    context = instruction
    for key in ID_FIELDS:
        token = key.replace("_", "_?")
        pattern = rf"(?<![a-z0-9_-]){token}\s*[=:：]\s*([a-zA-Z0-9_.:-]+)"
        match = re.search(pattern, instruction, re.I)
        if match:
            params[key] = match.group(1)
            if key not in {"site", "trace_id"}:
                context = re.sub(pattern, " ", context, flags=re.I)
    article = re.search(r"(?:资讯|新闻)\s*(?:编号|ID)\s*[=:：#]?\s*([a-zA-Z0-9_.-]+)", instruction, re.I)
    if article:
        params["news_id"] = article.group(1)
        context = context.replace(article.group(), " ")
    text = context.lower()
    selector = re.search(r"(?:站点|上线网站|网站)\s*[=:：]\s*([a-zA-Z0-9_.-]+)", instruction)
    if selector:
        params["site"] = selector.group(1)
    category = re.search(r"(?:球类|sport_?type|sport)\s*[=:：]\s*([a-z0-9_-]+|足球|篮球)", text)
    if category:
        params["sports"] = [category.group(1)]
    env = pack.environments.get("test")
    if env:
        sites = site_map(pack, env)
        mapping = site_aliases(sites)
        positions = sorted((text.index(label), value) for label, value in mapping.items() if contains(text, label))
        keys = list(dict.fromkeys(value for _, value in positions))
        explicit = str(params.get("site") or "").lower()
        if not explicit or explicit in mapping:
            if re.search(r"(?:所有|全部|全|9\s*个?|九个?)站点|9\s*个?镜像", text):
                keys = list(sites)
            if keys:
                params.pop("site", None)
                params["sites"] = keys
    text = browser_clients(text)
    aliases: dict[str, dict[str, tuple[str, ...]]] = {
        "sports": {"football": ("足球", "football"), "basketball": ("篮球", "basketball")},
        "clients": {
            "pc": ("电脑", "桌面", "pc"),
            "h5": ("h5", "移动网页"),
            "android": ("安卓", "android"),
            "ios": ("ios", "iphone", "苹果手机"),
        },
        "sources": {"konfi": ("konfi",), "db": ("db", "数据库", "落库"), "log": ("日志", "elk", "traceid", "trace_id")},
    }
    for key, groups in aliases.items():
        matches = [item for item, terms in groups.items() if any(contains(text, a) for a in terms)]
        if matches and key not in params:
            params[key] = matches
    if "电脑" in text and "手机" in text and "h5" not in params.get("clients", []):
        if not any(k in params.get("clients", []) for k in ("ios", "android")):
            params.setdefault("clients", []).append("h5")
    return params


def browser_clients(text: str) -> str:
    """A browser on a physical phone is still part of the Web account system."""
    return re.sub(
        r"(?:安卓|android|ios|iphone|苹果手机)\s*(?:真机)?\s*(?:上(?:的)?|端)?\s*(?:chrome|safari|浏览器|h5|移动网页)",
        " h5 ", text, flags=re.I,
    )


def business_plan(pack: ProjectPackConfig, instruction: str) -> dict[str, Any] | None:
    from app.core.target_env import is_primary_pack

    if not is_primary_pack(pack.slug) or outside_product(instruction):
        return None
    text = instruction.strip().lower()
    selected: list[str] = []
    if re.search(r"资讯|新闻|上线网站|发稿|稿件|英文稿|news_id|list_visible", text) or any(
        contains(text, k) for k in ("cross-end-sync", "news", "ct-news")
    ):
        selected.append("cross-end-sync")
    if (
        (re.search(r"撤回|撤掉|撤销|recall", text) and re.search(r"发言|消息|房间|进房|聊天|弹幕|chat", text))
        or contains(text, "chat-recall-reconnect")
        or contains(text, "ct-chat-recall")
    ):
        selected.append("chat-recall-reconnect")
    if (re.search(r"中场|半场|halftime|ct-ads-half", text) and re.search(r"广告|短片|轮播|ads?", text)) or contains(
        text, "halftime-ad-recovery"
    ):
        selected.append("halftime-ad-recovery")
    if not selected:
        return None
    targets = _parameters(pack, instruction)
    missing: list[str] = []
    chat = "chat-recall-reconnect" in selected
    if chat:
        clients = set(targets.get("clients", []))
        if contains(text, "app") or "原生" in text or any(k.startswith("app_") for k in targets):
            if not APP_CLIENTS.intersection(clients):
                targets.setdefault("clients", []).append("android")
        if contains(text, "web") or "网页端" in text:
            if not WEB_CLIENTS.intersection(clients):
                targets.setdefault("clients", []).extend(["pc", "h5"])
        requested = set(targets.get("clients", ["pc", "h5"]))
        if len(requested & APP_CLIENTS) == 1:
            missing.append("App 用户和弹幕独立，需另一个原生观察端，不能用 Web 消息替代")
        if len(requested & WEB_CLIENTS) == 1:
            missing.append("Web 聊天室需两端独立观察，不能用原生 App 补足")
    if "cross-end-sync" in selected:
        if re.search(
            r"置顶|排序|关联球队|关联球员|关联标签|关联比赛|关联联赛|发布耗时|延时|时延|晚出现|发布延迟|撤稿|下架", text
        ):
            missing.append("资讯投放检查不覆盖排序、关联、发布耗时或上下架变更")
        if re.search(r"西语|印尼语|阿拉伯语|葡语|俄语|日语|多语", text) and "locale" not in targets:
            missing.append("请指定目标站点与页面语言")
        if re.search(r"发(?:布|一篇)|创建|新增|修改|删除|勾选并保存|取消勾选", text):
            missing.append("仅读取已上线样本，不创建或修改资讯")
        if re.search(r"网球|排球|棒球|乒乓球|橄榄球", text):
            missing.append("仅支持足球与篮球，其他球类需人工核对")
        if re.search(r"指定资讯|按标题|该篇|这篇|这条稿|别按列表第一条", text) and not targets.get("news_id"):
            missing.append("需要具体 news_id，抽样结果仅供参考")
    if re.search(
        r"积分榜|热搜|支付|充值|注册|收藏|反馈|排行榜|礼物|派奖|签到|赔率|冒烟|占位|视觉|热[门搜]|禁言|拉黑|切屏|竖屏|全屏|"
        r"回放|录像|语言入口|时区|广告频次",
        text,
    ):
        missing.append("指令包含其他业务条件，需要单独核验")
    if re.search(r"原生|真机|\bapp\b|手机端", browser_clients(text)) and not APP_CLIENTS.intersection(targets.get("clients", [])):
        missing.append("需明确 Android 或 iOS，H5 不能作为原生设备证据")
    if re.search(r"(?:两|2|多)[部台]手机|一[部台]手机.*另[一1]?[部台]", text):
        mobile = {"h5", "android", "ios"}.intersection(targets.get("clients", []))
        if len(mobile) < 2:
            missing.append("需明确两台手机各自的端与设备，默认 PC、H5 不能证明两台手机的表现")
    if re.search(r"线上环境|生产环境|生产站|生产数据", text):
        missing.append("当前套件仅允许测试环境")
    for sid in selected:
        suite = pack.suites.get(sid)
        if (
            not suite
            or len(suite.steps) != 1
            or compute_effective_risk(pack, suite) != "L0"
            or not suite.steps[0].patrol_config
            or suite.steps[0].patrol_config.verification != FLOW_RULES[sid][1]
        ):
            raise ValueError("多端核验模板已变化，需要重新核对")
    primary = [FLOW_RULES[sid][0] for sid in selected]
    refs = list(dict.fromkeys([*primary, *(h["id"] for h in rule_hits(pack, text, priority=tuple(primary)))]))[:3]
    steps = [pack.suites[sid].steps[0].title for sid in selected]
    if chat:
        steps.insert(0, "Web 与 App 分别核对账号、房管、禁言、房间及撤回事件，各自保留异房对照。")
    if "CT-NEWS" in refs:
        steps.insert(0, "先查后台已上线资讯。球类相同且上线网站包含目标 node 时应展示，否则应隐藏。")
    return {
        "intent": "verify",
        "selected_suite_ids": selected,
        "targets": targets,
        "review": missing,
        "knowledge_refs": refs,
        "coverage": "partial" if missing else "planned",
        "summary": f"按 {len(selected)} 项业务目标逐端核验" + ("，另有待复核条件" if missing else ""),
        "plan_steps": [*steps, *missing],
        "requires_confirm": False,
        "risk_level": "L0",
        "explore_url": "",
        "explore_max_pages": 0,
        "ai_used": False,
    }


def goal_suite(pack: ProjectPackConfig, selected: list[str], review: list[str]) -> SuiteSpec:
    """Run all conditions as one parent with independently reported child cases."""
    steps = [pack.suites[sid].steps[0] for sid in selected]
    for index, reason in enumerate(review, 1):
        steps.append(StepSpec(id=f"REVIEW-{index}", title=reason, kind="review", platform="cross_end"))
    return SuiteSpec(
        suite_id=selected[0] if len(selected) == 1 else "business-verification",
        name=" + ".join(pack.suites[sid].name for sid in selected),
        category="cross_end",
        environment="test",
        tags=["business-verification"],
        steps=steps,
    )


def stored_targets(params: dict[str, Any]) -> dict[str, Any]:
    """Only retain allowed scalar target selectors, never raw runtime variables."""
    clean: dict[str, Any] = {}
    for key, value in params.items():
        if key not in TARGET_FIELDS:
            continue
        values = value if isinstance(value, list) else [value]
        if len(values) <= 12 and all(type(v) in (str, int) and len(str(v)) <= 240 for v in values):
            clean[key] = value
    return clean
