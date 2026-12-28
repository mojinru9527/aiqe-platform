"""Replay an explicit pair of live reads, never the cached values from the original run."""

from __future__ import annotations

import json
from typing import Any

from app.qa_agent.pack_loader import stable_digest

ENTITY_PAIR = "observed_entity_membership"


def dataset_keys(steps) -> dict[str, Any]:
    return {
        pair[side]: None
        for step in steps
        if step.kind == "cross_end_check" and step.patrol_config and step.patrol_config.entity_type == ENTITY_PAIR
        for pair in step.patrol_config.field_mappings
        for side in ("left", "right")
        if pair.get(side)
    }


def compile_pair(args: dict, dataset_ids: dict[str, str], index: int, relationship: dict | None) -> dict:
    left = dataset_ids.get(str(args.get("left_key") or ""))
    right = dataset_ids.get(str(args.get("right_key") or ""))
    if not left or not right or left == right or not relationship:
        raise ValueError("跨来源检查缺少两次独立的受控读取，不能省略后固化")
    return {
        "id": f"REACT-REL-{index:02d}",
        "kind": "cross_end_check",
        "platform": "cross_end",
        "title": str(args.get("label") or "逐项核验实体关联")[:160],
        "depends_on": [left, right],
        "risk_level": "L0",
        "oracle_ref": "两组实测记录逐项独立关联",
        "patrol_config": {
            "entity_type": ENTITY_PAIR,
            "field_mappings": [
                {
                    "left": left,
                    "right": right,
                    "relationship": json.dumps(relationship),
                    "left_path": str(args.get("left_path") or ""),
                    "right_path": str(args.get("right_path") or ""),
                }
            ],
        },
    }


def replay_pair(step, datasets: dict, recorder) -> dict:
    from app.qa_agent.react_agent import cross_check_datasets

    def blocked(reason):
        return {
            "outcome": "BLOCKED",
            "error_code": "PAIR_UNVERIFIED",
            "reasons": [reason],
            "artifact_ids": [],
            "assertions": [],
        }

    pairs = step.patrol_config.field_mappings
    if len(pairs) != 1:
        return blocked("关联检查需明确两侧来源")
    pair = pairs[0]
    left, right = (datasets.get(pair.get(side)) for side in ("left", "right"))
    if not left or not right or left[0] == right[0]:
        return blocked("缺少两个独立来源的本轮完整证据")
    try:
        keys = json.loads(pair.get("relationship") or "{}")
    except ValueError:
        return blocked("原始关联键格式无效")
    if not keys or not isinstance(keys, dict) or not all(isinstance(v, str) and v for v in keys.values()):
        return blocked("缺少原始关联键")
    result = cross_check_datasets(
        left[1],
        right[1],
        left_path=pair.get("left_path", ""),
        right_path=pair.get("right_path", ""),
        label=step.title,
        frozen_keys=keys,
    )
    complete = result["complete"]
    uncertain = (
        result["incomplete"]
        or result["truncated"]
        or result["ambiguous_count"]
        or not (result["left_count"] and result["right_count"])
    )
    status = "PASS" if complete else "BLOCKED" if uncertain else "FAIL"
    detail = {**result, "mapping": pair, "observations": [stable_digest(left[1]), stable_digest(right[1])]}
    artifact = recorder.save_json(step.id, "entity_join.json", "crosscheck", detail)
    reason = "关联不唯一或缺少完整数据" if uncertain else "存在未匹配的业务实体"
    return {
        "outcome": status,
        "error_code": "" if complete else "ENTITY_JOIN_" + status,
        "reasons": [] if complete else [reason],
        "artifact_ids": [artifact["id"]],
        "assertions": [
            {
                "kind": "entity_join",
                "status": status,
                "expected": result["left_count"],
                "actual": result["matched_count"],
                "oracle_ref": step.oracle_ref,
            }
        ],
        "detail": {k: v for k, v in result.items() if k.endswith("_count")},
    }


def documented_membership(instruction: str, paths: list[str], keys: dict[str, str], rules: list[dict]) -> bool:
    """Legacy read-only membership checks require a declared pair and explicit field contract."""
    import re
    from urllib.parse import urlsplit

    if len(instruction) > 300 or not keys or len(paths) != 2 or any(not p for p in paths):
        return False
    resources = [urlsplit(p).path.rstrip("/").rsplit("/", 1)[-1] for p in paths]
    if len(set(resources)) != 2 or not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{2,}", p) for p in resources):
        return False
    if re.search(r"应为|等于|数值|金额|数量|时限|不含|不能|禁止|不得|不应|没有|[0-9=<>]", instruction):
        return False
    authored = [r["title"] + " " + r["detail"] for r in rules if r.get("source") == "pack_baseline"]

    def declares(rule, name):
        return re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", rule)

    eligible = [rule for rule in authored if any(declares(rule, p) for p in resources)]
    paired = [
        rule
        for rule in eligible
        if all(declares(rule, p) for p in resources)
        and re.search(r"交集|交叉|关联|联查|是否含|membership|join", rule, re.I)
    ]

    def canonical(key):
        return key.lstrip("_").replace("_", ".").lower()

    if not any(all(declares(rule, canonical(k)) for k in [*keys, *keys.values()]) for rule in paired):
        return False
    # A user can request a page interaction as well. Its execution is verified independently.
    text = re.sub(
        r"核验|查看|检查|检测|请|页面交互|是否含|关联|联查|交叉|对账|核对|及|并|和|与|的|[\s，。？、]+", "", instruction
    )
    used_pair = False
    while text:
        width = next((n for n in range(len(text), 1, -1) if any(text[:n] in desc for desc in eligible)), 0)
        if not width:
            return False
        used_pair |= any(text[:width] in desc for desc in paired)
        text = text[width:]
    return used_pair
