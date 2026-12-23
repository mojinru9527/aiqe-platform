"""Bounded, source-attributed rule matches for the planner and exploratory tools."""

from __future__ import annotations

import re
from typing import Any

from app.qa_agent.schema import ProjectPackConfig


def contains(text: str, term: str) -> bool:
    """Keep ASCII identifiers whole even when adjacent to CJK text."""
    return bool(re.search(r"(?<![a-z0-9_-])" + re.escape(term.lower()) + r"(?![a-z0-9_-])", text.lower()))


def rule_hits(
    pack: ProjectPackConfig,
    query: str,
    *,
    priority: tuple[str, ...] = (),
    limit: int = 3,
) -> list[dict[str, Any]]:
    text = query.casefold()
    found: dict[str, dict[str, Any]] = {}
    for rule in pack.sources.business_rules:
        key = str(rule.get("id") or "").strip()
        if not key:
            continue
        aliases = rule.get("aliases", [])
        if not isinstance(aliases, list):
            aliases = []
        terms = [rule.get("title"), rule.get("form_key"), *aliases]
        if key in priority:
            rank = 300 - priority.index(key)
        elif contains(text, key):
            rank = 200
        elif any(isinstance(k, str) and len(k.strip()) >= 2 and contains(text, k) for k in terms):
            rank = 100
        else:
            continue
        found[key] = {
            "id": key,
            "title": str(rule.get("title", key))[:140],
            "source": "sources.yaml",
            "excerpt": str(rule.get("detail", ""))[:450],
            "rank": rank,
        }
    return sorted(found.values(), key=lambda row: -row["rank"])[: min(3, max(1, limit))]


def relevant_excerpt(value: str, terms: list[str], size: int) -> str:
    pos = next((value.lower().find(term) for term in terms if term in value.lower()), -1)
    if pos < 0:
        return ""
    start = max(0, pos - size // 4)
    return value[start : start + size]
