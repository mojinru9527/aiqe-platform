"""Admin-first news selection and visibility checks for the Camel sports pack."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.schema import EnvironmentProfile, MatrixSiteItem, ProjectPackConfig
from app.qa_agent.verification.checks import Unavailable

ADMIN_QUERY = "/ee/sports_live/News/query"
VISIBLE_LIST = "/camel-service/ee/news/list_visible"
LANGUAGES = {
    "en": "0",
    "ar": "1",
    "hi": "2",
    "bn": "3",
    "id": "4",
    "es": "5",
    "pt-BR": "6",
    "pt-PT": "7",
    "tr": "8",
    "ru": "9",
}
SPORTS = {
    "football": "football",
    "足球": "football",
    "1": "football",
    "basketball": "basketball",
    "篮球": "basketball",
    "2": "basketball",
}
NODE = re.compile(r"[A-Za-z0-9_-]{1,80}")


def sport_name(value: Any) -> str:
    sport = SPORTS.get(str(value).strip().lower())
    if sport is None:
        raise Unavailable("球类缺失或不支持，需指定足球或篮球")
    return sport


def selected_nodes(value: Any) -> frozenset[str]:
    """An explicit empty selection is different from an unavailable field."""
    if isinstance(value, str):
        value = value.strip()
        if value.startswith("["):
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise Unavailable("上线网站格式无效") from exc
        else:
            value = re.split(r"[,，]", value) if value else []
    if not isinstance(value, list) or any(
        not isinstance(n, str) or not NODE.fullmatch(n.strip()) or n.strip().lower() in {"null", "undefined", "none"}
        for n in value
    ):
        raise Unavailable("上线网站缺失或未取得完整 node 列表")
    return frozenset(n.strip() for n in value)


def required_value(row: dict[str, Any], key: str) -> str:
    value = row.get(key)
    if type(value) not in (int, str) or not str(value).strip():
        raise Unavailable(f"资讯记录缺少 {key}")
    return str(value).strip()


def normalize_title(title: str) -> str:
    return " ".join(title.split())


@dataclass(frozen=True)
class Article:
    key: str
    record_id: str
    group_id: str
    language: str
    title: str
    sport: str
    nodes: frozenset[str]

    @classmethod
    def from_admin(cls, row: dict[str, Any]) -> Article:
        if str(row.get("audit_status")) != "1" or str(row.get("sport_live_news_show")) != "1":
            raise Unavailable("请选用审核通过且已上线的资讯样本")
        return cls(
            key=required_value(row, "news_id"),
            record_id=required_value(row, "id"),
            group_id=required_value(row, "groupId"),
            language=required_value(row, "language"),
            title=normalize_title(required_value(row, "sport_live_news_title")),
            sport=sport_name(row.get("sportType")),
            nodes=selected_nodes(row.get("nodes")),
        )

    def expected(self, sport: str, node: str) -> bool:
        if not node or not NODE.fullmatch(node):
            raise Unavailable("站点 node 映射缺失")
        return self.sport == sport_name(sport) and node in self.nodes

    def same_record(self, row: dict[str, Any]) -> bool:
        return (
            required_value(row, "news_id") == self.key
            and required_value(row, "id") == self.record_id
            and required_value(row, "groupId") == self.group_id
            and required_value(row, "language") == self.language
            and sport_name(row.get("sportType")) == self.sport
            and ("nodes" not in row or selected_nodes(row["nodes"]) == self.nodes)
            and normalize_title(required_value(row, "sport_live_news_title")) == self.title
        )


def site_map(pack: ProjectPackConfig, env: EnvironmentProfile) -> dict[str, MatrixSiteItem]:
    """Site identity is the configured environment key. Two sites can share a node."""
    matrix = pack.suites.get("multi-site-i18n")
    if not matrix or env.is_production:
        return {}
    by_url = {url.rstrip("/"): key for key, url in env.extra_urls.items()}
    result: dict[str, MatrixSiteItem] = {}
    for step in matrix.steps:
        if not step.patrol_config or step.kind != "matrix_patrol":
            continue
        for site in step.patrol_config.sites:
            origin = normalize_origin(site.test_url)
            key = by_url.get(origin)
            if not key or not site.news_path:
                continue
            if (
                key in result
                or not NODE.fullmatch(site.node)
                or not site.news_sports
                or not re.fullmatch(r"/[a-zA-Z0-9/_-]+", site.news_path)
                or site.news_path.startswith("//")
                or origin not in pack.target_boundary.allowed_origins
                or origin in pack.target_boundary.prod_origins
                or site.test_url.rstrip("/") != origin
            ):
                raise Unavailable("站点、球类或 node 映射配置有误")
            result[key] = site
    return result


def site_aliases(sites: dict[str, MatrixSiteItem]) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for key, site in sites.items():
        for label in [key, site.site_key, urlsplit(site.prod_url).hostname, urlsplit(site.test_url).hostname]:
            if label:
                aliases[label.lower()] = key
                aliases[label.lower().removeprefix("www.")] = key
        if sum(s.node == site.node for s in sites.values()) == 1:
            aliases[site.node.lower()] = key
    from app.core.target_env import primary_site_aliases

    primary_key = "g3_tv" if "g3_tv" in sites else ("primary" if "primary" in sites else "")
    if primary_key:
        aliases.update(dict.fromkeys(primary_site_aliases(), primary_key))
    return aliases


def choose_article(
    records: list[dict[str, Any]],
    key: str,
    language: str,
    sports: list[str],
    node: str,
) -> Article:
    if key:
        if len(records) != 1 or str(records[0].get("news_id")) != key:
            raise Unavailable("后台未按 news_id 唯一命中目标，不能使用默认首行")
        return Article.from_admin(records[0])
    for row in records:
        try:
            sample = Article.from_admin(row)
        except Unavailable:
            continue
        if sample.language == language and any(sample.expected(s, node) for s in sports):
            return sample
    raise Unavailable("后台抽样页没有符合球类和上线网站的样本，可指定 news_id 核验")


def query_body(language: str, sport: str, *, key: str = "", size: int = 15) -> dict[str, Any]:
    filters = {"language": language, "sportType": sport_name(sport)}
    if key:
        filters["news_id"] = key
    return {
        "page": 1,
        "size": size,
        "sorts": [{"key": "top", "sort": "desc"}, {"key": "updateTime", "sort": "desc"}],
        "queryList": [
            {"isOrNotRange": 0, "key": k, "type": "String", "value1": v, "value2": ""} for k, v in filters.items()
        ],
    }


def aggregate_query_body(language: str) -> dict[str, Any]:
    """Unfiltered reference only. This must never replace a sport-specific visibility check."""
    body = query_body(language, "football")
    body["queryList"] = [q for q in body["queryList"] if q["key"] != "sportType"]
    return body


def read_page(response: Any, limit: int, *, size: int | None = None) -> tuple[list[dict[str, Any]], int]:
    if response.status_code != 200 or len(response.content) > limit:
        raise Unavailable("查询未成功或响应被截断")
    try:
        body = response.json()
    except ValueError as exc:
        raise Unavailable("查询未返回有效 JSON，请检查登录态") from exc
    if (
        not isinstance(body, dict)
        or type(body.get("status")) is not int
        or body["status"] != 200
        or type(body.get("code", 0)) is not int
        or body.get("code", 0) not in (0, 200)
        or body.get("success", True) is not True
        or not isinstance(body.get("data"), dict)
    ):
        raise Unavailable("查询业务状态或数据结构异常")
    data = body["data"]
    rows, total = data.get("records"), data.get("total")
    if (
        not isinstance(rows, list)
        or not all(isinstance(row, dict) for row in rows)
        or type(total) is not int
        or total < len(rows)
        or type(data.get("current")) is not int
        or data["current"] != 1
        or (size is not None and (data.get("size") != size or len(rows) != min(size, total)))
    ):
        raise Unavailable("分页回显、总数或记录结构不符")
    return rows, total
