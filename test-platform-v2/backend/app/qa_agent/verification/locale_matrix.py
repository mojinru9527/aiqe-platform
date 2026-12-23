"""Narrow a Test5 locale patrol using only configured sites and their own locales."""
from __future__ import annotations

import re
from typing import Any

from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.schema import MatrixSiteItem, ProjectPackConfig, StepSpec
from app.qa_agent.verification.news import site_aliases, site_map
from app.qa_agent.verification.retrieval import contains

MATRIX_SUITE = "multi-site-i18n"
_LANGUAGES = {
    "en": ("英文", "英语"), "ar": ("阿语", "阿拉伯语"), "es": ("西语", "西班牙语"),
    "id": ("印尼语", "印尼文"), "pt-br": ("巴西葡语", "巴西葡萄牙语"), "pt-pt": ("葡萄牙葡语",),
    "tr": ("土耳其语",), "hi": ("印地语",), "bn": ("孟加拉语",),
}
_SELECTOR = re.compile(
    r"(?<![a-z0-9_-])(site|站点|网站|node|节点|locale|语种|语言)\s*[=:：]\s*"
    r"(主站|[a-z0-9_.-]+(?:[,，、][a-z0-9_.-]+(?![a-z0-9_.-]*\s*[=:：]))*|)", re.I
)


def _identity(site: MatrixSiteItem, locales: list[str]) -> dict[str, Any]:
    return {"node": site.node, "locales": locales, "site_digest": stable_digest(site.model_dump(mode="json"))}


def matrix_name(scope: dict[str, Any]) -> str:
    entries = sum(len(item["locales"]) for item in scope.values())
    return f"定向语言巡检（{len(scope)} 个站点，{entries} 个入口）"


def matrix_selection(pack: ProjectPackConfig, text: str, review: list[str]) -> dict[str, Any] | None:
    """None keeps the full matrix. An empty mapping must never run a default patrol."""
    sites = site_map(pack, pack.environments["test"])
    aliases = site_aliases(sites)
    if "score_id" in sites:
        aliases["scoreid"] = "score_id"
    words = _SELECTOR.sub(" ", text.lower())
    requested = {k for label, k in aliases.items() if contains(words, label)}
    languages = {lang for lang, labels in _LANGUAGES.items() if any(label in words for label in labels)}
    nodes: set[str] = set()
    for match in _SELECTOR.finditer(text.lower()):
        key, value = match.groups()
        values = set(re.split(r"[,，、]", value))
        if key in ("site", "站点", "网站"):
            if values - aliases.keys():
                review.append("所选站点未登记，需核对语言入口的站点标识")
                return {}
            requested.update(aliases[v] for v in values)
        elif key in ("node", "节点"):
            nodes.update(values)
        else:
            languages.update(values)
    if not (requested or languages or nodes):
        return None
    if nodes:
        candidates = {k for k, s in sites.items() if s.node.lower() in nodes}
        if nodes != {sites[k].node.lower() for k in requested or candidates} or not requested.issubset(candidates):
            review.append("指定节点未登记或与站点映射不符，需核对站点与节点")
            return {}
        requested = requested or candidates
    if languages - {lang.lower() for s in sites.values() for lang in s.locales}:
        review.append("所选语种未登记，需核对语言入口配置")
        return {}
    selected: dict[str, Any] = {}
    for key, site in sites.items():
        if requested and key not in requested:
            continue
        locales = [loc for loc in site.locales if not languages or loc.lower() in languages]
        if requested and languages and len(locales) < len(languages):
            review.append(f"{key} 未配置部分目标语种，不能确认这些入口")
        if locales:
            selected[key] = _identity(site, locales)
    if not selected and not review:
        review.append("目标范围未匹配已登记的语言入口")
    return selected


def scoped_matrix_step(pack: ProjectPackConfig, step: StepSpec, scope: dict[str, Any]) -> StepSpec:
    """Re-resolve on retest. Never turn a stored target into a caller-provided origin."""
    config = step.patrol_config
    if not scope or not config or step.kind != "matrix_patrol":
        raise ValueError("语言入口核验范围无效")
    current = site_map(pack, pack.environments["test"])
    selected = []
    for key, target in scope.items():
        site = current.get(key)
        if not site or site not in config.sites or not isinstance(target, dict):
            raise ValueError("语言入口的站点配置已变化")
        values = target.get("locales")
        if not isinstance(values, list) or not values or values != [loc for loc in site.locales if loc in values]:
            raise ValueError("语言入口的目标语种无效")
        if target != _identity(site, values):
            raise ValueError("语言入口的站点或节点映射已变化")
        selected.append(site.model_copy(update={"locales": list(values)}))
    narrowed = config.model_copy(update={"sites": selected})
    return step.model_copy(update={"patrol_config": narrowed, "title": "按指定站点与语种检查语言入口"})
