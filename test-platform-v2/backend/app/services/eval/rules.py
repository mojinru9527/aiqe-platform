"""Typed comparisons. Facts come only from the collector, never from model text."""

from __future__ import annotations

import re
from typing import Any

from app.services.eval.evidence import Check, check


def _list(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v.strip() for v in value)


def _valid(value: Any) -> bool:
    return (type(value) in (str, int, bool) and value != "") or _list(value)


def _equal(left: Any, right: Any) -> bool | None:
    if not _valid(left) or not _valid(right) or type(left) is not type(right):
        return None
    return left == right


def _member(left: Any, right: Any) -> bool | None:
    return right in left if _list(left) and isinstance(right, str) and right else None


def _titles(values: Any, _: Any) -> bool | None:
    if not _list(values):
        return None
    return not any(
        re.search(r"\b(?:this\s+is\s+title|lorem ipsum|untitled|placeholder)\b|占位标题", t, re.I) for t in values
    )


def _permission(status: Any, _: Any) -> bool | None:
    return status in (401, 403) if type(status) is int and 100 <= status < 500 else None


def _exclude(left: Any, right: Any) -> bool | None:
    found = _member(left, right)
    return None if found is None else not found


def _order(left: Any, right: Any) -> bool | None:
    return _equal(left, right) if _list(left) and _list(right) else None


RULES = {
    "field_equals": _equal,
    "list_contains": _member,
    "list_excludes": _exclude,
    "list_order_equals": _order,
    "sport_isolation": _equal,
    "site_isolation": _member,
    "locale_consistency": _equal,
    "readback_consistent": _equal,
    "cross_client_consistency": _order,
    "state_transition_valid": _order,
    "permission_denied": _permission,
    "no_placeholder_content": _titles,
}


def evaluate(kind: str, observed: Any, expected: Any = None, *, label: str = "") -> Check:
    comparator = RULES.get(kind)
    passed = comparator(observed, expected) if comparator else None
    title = label or kind
    if kind in {"no_placeholder_content", "permission_denied"}:
        return check(title, passed, True)
    return {
        "check": title,
        "expected": expected,
        "actual": observed,
        "status": "BLOCKED" if passed is None else ("PASS" if passed else "FAIL"),
    }
