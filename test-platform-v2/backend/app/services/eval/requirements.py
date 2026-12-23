"""Keep original clauses. Only fully understood clauses may be reduced to a named check."""

from __future__ import annotations

import re

from app.services.eval.evidence import check

BASE = (
    r"(?:请)?(?:验证|检查|核验)?(?:英文|英语|English)(?:资讯|新闻)(?:页面|列表)?(?:默认|首屏|首次|直达|初始)(?:仅|只能|只)?(?:展示|显示|为|选中)?足球(?:资讯|稿|新闻)?",
    r"切(?:换到|换至|换|到|至)篮球(?:后(?:只能|只|仅)?(?:展示|显示)篮球(?:资讯|稿)?)?",
    r"(?:再)?(?:切回|返回)足球(?:后恢复(?:正确|原有)?列表)?",
    r"(?:四端核对|核对|所有资讯|所有|资讯)?标题(?:与接口一致|一致|完整)",
    r"(?:所有资讯|所有|资讯)?(?:标题)?(?:不得存在|不得出现|不能出现|禁止|无|没有|不允许)(?:占位(?:标题|文案)?|thisistitle)",
    r"(?:请)?(?:同时)?(?:核对|核验|验证)?(?:接口、Web、Android和iOS|接口|Web|Android|和iOS|iOS|四端|四端核验|Web和接口以及安卓、苹果四端|Web和接口以及安卓|苹果四端|Android和iOS)(?:的展示结果)?",
    r"(?:并)?给出版本放行建议",
)
PREFIX = r"(?P<client>Android|安卓|iOS|iPhone|Web|接口|四端)?(?:端)?(?:所有|每条)?(?P<sport>足球|篮球)?(?:资讯|新闻)?"
NUMBER = r"(?:\d{1,5}|[一二三四五六七八九十])"
RULES = {
    "count": rf"(?P<op>至少|不少于|不得少于|最多|不得多于|只能|恰好|仅)"
             rf"(?:展示|显示|有)?(?P<value>{NUMBER})(?:条|篇)(?:资讯|新闻)?",
    "prefix": r"标题(?:必须|均须|需)?以(?P<value>.+?)开头",
    "length": rf"标题(?:长度)?(?:最多|不超过|不得超过)(?P<value>{NUMBER})个?字符",
    "exclude": r"标题(?:不能|禁止|不得|不应)包含(?P<value>[A-Za-z0-9_\u4e00-\u9fff]+)",
}
TARGETS = {
    "android": "android_real_chrome",
    "安卓": "android_real_chrome",
    "iphone": "ios_real_safari",
    "ios": "ios_real_safari",
    "web": "desktop_chromium",
    "接口": "api",
}


def clauses(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"[。；;，,\n！!？?]+", text) if s.strip()]


def parse(clause: str) -> dict | None:
    for kind, pattern in RULES.items():
        matched = re.fullmatch(PREFIX + pattern, clause, re.I)
        if not matched:
            continue
        value = matched["value"].strip()
        if kind in ("count", "length"):
            value = int(value) if value.isdecimal() else "〇一二三四五六七八九十".index(value)
        if kind == "prefix" and (not value or re.search("且|并|或者|不得|必须", value)):
            return None
        return dict(
            kind=kind,
            client=TARGETS.get((matched["client"] or "").lower()),
            sport={"足球": "football", "篮球": "basketball"}.get(matched["sport"]),
            op=matched.groupdict().get("op"),
            value=value,
            source=clause,
        )
    return None


def partition(text: str) -> tuple[list[dict], list[str]]:
    rules = []
    extra = []
    for clause in clauses(text):
        rule = parse(clause)
        if rule:
            rules.append(rule)
        elif not any(re.fullmatch(p, re.sub(r"\s+", "", clause), re.I) for p in BASE):
            extra.append(clause)
    return rules, extra


def evaluate(rule: dict, ids: list, titles: list) -> dict:
    value = rule["value"]
    result = None
    observed: int | list | None = None
    if ids and all(ids):
        if rule["kind"] == "count":
            observed = len(ids)
            if rule["op"] in ("至少", "不少于", "不得少于"):
                result = observed >= value
            elif rule["op"] in ("最多", "不得多于"):
                result = observed <= value
            else:
                result = observed == value
        elif len(titles) == len(ids) and all(isinstance(t, str) and t.strip() for t in titles):
            if rule["kind"] == "prefix":
                observed = [i for i, t in zip(ids, titles, strict=True) if not t.startswith(value)]
            elif rule["kind"] == "length":
                observed = [i for i, t in zip(ids, titles, strict=True) if len(t) > value]
            elif rule["kind"] == "exclude":
                observed = [i for i, t in zip(ids, titles, strict=True) if value.casefold() in t.casefold()]
            if observed is not None:
                result = not observed
    return {**check(rule["source"], result, True), "observation": observed}
