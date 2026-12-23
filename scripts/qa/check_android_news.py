"""Compare the foreground Android News list to public Test5 data. Never enters a user account."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "test-platform-v2" / "backend"))

from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.verification.checks import Unavailable
from app.qa_agent.verification.news import (
    LANGUAGES,
    VISIBLE_LIST,
    Article,
    aggregate_query_body,
    normalize_title,
    read_page,
)

PACKAGE = os.environ.get("AIQE_ANDROID_PACKAGE", "com.example.demoapp")
DEVICE = "android"
CARD = re.compile(r"(.+), (\d{4}-\d{2}-\d{2}), .+")


def _adb(*args: str) -> bytes:
    try:
        return subprocess.run(["adb", *args], capture_output=True, check=True, timeout=25).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unavailable("ADB 不可用或没有唯一的已授权测试设备") from exc


def _check_foreground() -> None:
    state = _adb("shell", "dumpsys", "window").decode("utf-8", "replace")
    focus = re.search(r"mCurrentFocus=[^\n]*?\bu\d+\s+([^ }/]+)", state)
    if not focus or focus[1] != PACKAGE:
        raise Unavailable("请在 Android 测试机前台打开 Camel News 的 All 列表")


def _read_cards(raw: bytes) -> list[tuple[str, str]]:
    start = raw.find(b"<hierarchy")
    end = raw.find(b"</hierarchy>")
    if start < 0 or end < start or len(raw) > 4 * 1024 * 1024:
        raise Unavailable("无法读取稳定的原生控件树")
    try:
        tree = ET.fromstring(raw[start : end + len(b"</hierarchy>")])
    except ET.ParseError as exc:
        raise Unavailable("控件树不完整") from exc
    labels = set()
    cards = []
    for element in tree.iter("node"):
        a = element.attrib
        if a.get("package") != PACKAGE or a.get("password") != "false" or a.get("visible-to-user") == "false":
            continue
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", a.get("bounds", ""))
        if not bounds or int(bounds[1]) >= int(bounds[3]) or int(bounds[2]) >= int(bounds[4]):
            continue
        labels.add(a.get("text"))
        card = CARD.fullmatch(a.get("content-desc", ""))
        if card and a.get("clickable") == "true":
            children = {
                normalize_title(n.get("text", ""))
                for n in element.iter("node")
                if n.get("package") == PACKAGE
                and n.get("password") == "false"
                and n.get("visible-to-user") != "false"
                and n.get("text")
            }
            identity = normalize_title(card[1]), card[2]
            if not identity[0] or not set(identity) <= children:
                raise Unavailable("卡片摘要与可见标题或日期不一致")
            cards.append(identity)
    if not {"News", "All"} <= labels or not cards:
        raise Unavailable("缺少 News、All 入口或可核对的标题和发布日期")
    return cards


def compare(rows: list[dict[str, Any]], total: int, cards: list[tuple[str, str]], node: str) -> dict[str, Any]:
    expected = []
    for row in rows:
        item = Article.from_admin(row)
        date = str(row.get("publishTime", ""))[:10]
        if item.language != LANGUAGES["en"] or node not in item.nodes or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            raise Unavailable("公开列表的节点、语言或发布日期无法核对")
        expected.append((item.title, date))
    if (
        not expected
        or len(set(expected)) != len(expected)
        or len(set(cards)) != len(cards)
        or len({row["news_id"] for row in rows}) != len(rows)
    ):
        raise Unavailable("没有可唯一对照的标题和发布日期")
    count = sum((Counter(expected) & Counter(cards)).values())
    complete = len(cards) == len(expected) == total
    return {
        "public_total": total,
        "visible_cards": len(cards),
        "matched_title_and_date": count,
        "same_order": cards == expected,
        "status": ("SAME_VISIBLE_LIST" if cards == expected else "DIFFERENT_VISIBLE_LIST")
        if complete
        else "INCOMPLETE",
    }


def observe() -> dict[str, Any]:
    pack = discover_packs()["demo-webapp"]
    env = pack.environments["test"]
    config = pack.suites["cross-end-sync"].steps[0].patrol_config
    channel = config.native_news_channels.get(DEVICE) if config else None
    if (
        env.is_production
        or env.api_url != "https://api.example.test"
        or env.api_url not in pack.target_boundary.allowed_origins
        or env.api_url in pack.target_boundary.prod_origins
        or VISIBLE_LIST not in pack.target_boundary.allowed_read_post_paths
        or not channel
        or channel.node != "app"
        or channel.news_locale != "en"
    ):
        raise Unavailable("未配置 Test5 Android 的英语资讯节点")
    _check_foreground()
    raw = _adb("exec-out", "uiautomator", "dump", "--compressed", "/dev/stdout")
    _check_foreground()
    cards = _read_cards(raw)
    observed = datetime.now(UTC).isoformat(timespec="milliseconds")
    # The native list is an aggregate. An all-sports comparison cannot prove a selected sport.
    body = aggregate_query_body(LANGUAGES["en"])
    with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
        response = client.post(
            env.api_url + VISIBLE_LIST,
            json=body,
            headers={**pack.target_boundary.default_headers, "node": channel.node, "Device": "ANDROID"},
        )
    rows, total = read_page(response, pack.target_boundary.max_response_bytes, size=15)
    return {
        "observed_utc": observed,
        "api_environment": "test5",
        "package": PACKAGE,
        "node": channel.node,
        "scope": "Native visible cards vs public feed. No admin, device endpoint or sport-tab attestation.",
        "tree_sha256": hashlib.sha256(raw).hexdigest(),
        "response_sha256": hashlib.sha256(response.content).hexdigest(),
        **compare(rows, total, cards, channel.node),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test5", required=True, action="store_true")
    parser.parse_args()
    try:
        result = observe()
    except Unavailable as error:
        parser.error(str(error))
    except httpx.HTTPError:
        parser.error("Test5 公开资讯读取失败")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit({"SAME_VISIBLE_LIST": 0, "DIFFERENT_VISIBLE_LIST": 1, "INCOMPLETE": 2}[result["status"]])
