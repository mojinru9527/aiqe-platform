"""Explicitly authorized Test5 chat actions, separate from read-only event verification."""
from __future__ import annotations

import hashlib
import re
import secrets
import string
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from app.core.target_env import target_admin_url

_ADMIN = target_admin_url()
_FORBIDDEN = "/ee/account/ForbiddenUsers"
_RULES = "/ee/account/ForbidSensitiveWords"


class AuthenticatedSpeaker(Protocol):
    """Identity returned by the current Test5 login, never a task-supplied moderation target."""

    uid: str
    headers: dict[str, str]

    def guard(self) -> None:
        """Raise when this account no longer holds its lease."""


class SpeechBlocked(RuntimeError):
    """No message may be submitted without a complete, unambiguous mute check."""


@dataclass(frozen=True)
class MuteReceipt:
    matched: int
    removed: int
    readbacks: tuple[str, ...]


@dataclass(frozen=True)
class WebChatMarker:
    """An isolated Web test marker. Never accept an ordinary chat message as a rule."""

    text: str = field(default_factory=lambda: "qaverify" + "".join(secrets.choice(string.ascii_lowercase)
                                                                 for _ in range(13)), init=False)
    message_id: str = field(default_factory=lambda: str(uuid.uuid4()), init=False)


@dataclass
class RecallReceipt:
    command_ms: int = 0
    confirmed_ms: int = 0
    row_id: str = ""
    removed: bool = False
    digests: list[str] = field(default_factory=list)


def _identifier(value: Any) -> str:
    if type(value) not in (str, int) or not re.fullmatch(r"[1-9][0-9]{0,19}", str(value)):
        raise SpeechBlocked("禁言查询缺少有效标识")
    return str(value)


def _post(
    client: httpx.Client, action: str, data: dict[str, str], *, path: str = _FORBIDDEN,
) -> tuple[dict[str, Any], str]:
    if str(client.base_url) not in {_ADMIN, _ADMIN + "/"} or client.params:
        raise SpeechBlocked("仅允许在 Test5 运营后台操作")
    if path not in {_FORBIDDEN, _RULES} or action not in {"query", "del", "add"}:
        raise SpeechBlocked("未识别的运营操作")
    if action == "add" and path != _RULES:
        raise SpeechBlocked("不能新增用户禁言")
    menu = "禁言管理" if path == _FORBIDDEN else "自动封禁敏感词管理"
    try:
        response = client.post(
            f"{path}/{action}", headers={"X-Requested-With": "XMLHttpRequest"}, follow_redirects=False,
            json=data if action == "add" else None, data=None if action == "add" else data,
        )
        value = response.json()
    except (ValueError, httpx.HTTPError):
        raise SpeechBlocked(f"{menu}请求失败，暂停操作") from None
    if (
        response.status_code != 200 or not isinstance(value, dict)
        or type(value.get("status")) is not int or value["status"] != 200
        or value.get("success", True) is not True or value.get("data") is False
        or type(value.get("code", 0)) is not int or value.get("code", 0) not in (0, 200)
    ):
        raise SpeechBlocked(f"{menu}未确认操作，暂停操作")
    return value, hashlib.sha256(response.content).hexdigest()


def speak_after_mute_check[Reply](
    client: httpx.Client,
    speaker: AuthenticatedSpeaker,
    send: Callable[[AuthenticatedSpeaker], Reply],
    *,
    allow_removal: bool = False,
) -> tuple[MuteReceipt, Reply]:
    """Check just before every send. Remove only the exact, unchanged rows verified for this login."""
    uid = _identifier(speaker.uid)
    digests: list[str] = []

    def guard() -> None:
        speaker.guard()
        headers = httpx.Headers(speaker.headers)
        if headers.get("device", "").upper() != "WEB" or headers.get("node") != "camel":
            raise SpeechBlocked("主站禁言管理只处理已核实的 Web 发言账号，App 需独立查询")
        if speaker.uid != uid or headers.get("uid") != uid or not headers.get("accessToken"):
            raise SpeechBlocked("发言身份与登录凭据不一致")

    def query() -> dict[str, dict[str, Any]]:
        guard()
        value, digest = _post(client, "query", {"current": "1", "size": "100", "userId": uid})
        digests.append(digest)
        page = value.get("data")
        if not isinstance(page, dict) or not isinstance(page.get("records"), list):
            raise SpeechBlocked("禁言查询缺少记录列表")
        rows = page["records"]
        if type(page.get("total")) is not int or page["total"] != len(rows) or len(rows) > 100:
            raise SpeechBlocked("禁言查询未返回全部匹配记录")
        matched = {}
        for row in rows:
            if not isinstance(row, dict) or _identifier(row.get("userId")) != uid:
                raise SpeechBlocked("禁言查询包含非当前发言用户，暂停操作")
            row_id = _identifier(row.get("id"))
            if row_id in matched:
                raise SpeechBlocked("禁言记录标识重复")
            matched[row_id] = row
        return matched

    original = query()
    if original and allow_removal is not True:
        raise SpeechBlocked("当前发言账号存在禁言记录，尚未授权移除")
    remaining = original.copy()
    for row_id in original:
        if query() != remaining:
            raise SpeechBlocked("禁言记录已变化，暂停操作")
        guard()
        _post(client, "del", {"id": row_id})
        del remaining[row_id]
    if original and query():
        raise SpeechBlocked("移除后仍有禁言记录，暂停发言")
    guard()
    receipt = MuteReceipt(len(original), len(original) - len(remaining), tuple(digests))
    return receipt, send(speaker)


@contextmanager
def temporary_test_recall(
    client: httpx.Client,
    marker: WebChatMarker,
    *,
    checkpoint: Callable[[RecallReceipt], None],
) -> Iterator[RecallReceipt]:
    """Trigger the authorized Test5 Web recall and verify cleanup even after an uncertain POST.

    The caller holds the admin lease, persists the receipt, and verifies the two viewers and
    control room independently. A confirmed rule alone never means the message disappeared.
    """
    if type(marker) is not WebChatMarker or not re.fullmatch(r"qaverify[a-z]{13}", marker.text):
        raise SpeechBlocked("仅允许使用本轮生成的测试标记")
    receipt = RecallReceipt()

    def call(action: str, values: dict[str, str]) -> dict[str, Any]:
        value, digest = _post(client, action, values, path=_RULES)
        receipt.digests.append(digest)
        return value

    def lookup() -> str:
        page = call("query", {"current": "1", "size": "100", "content": marker.text}).get("data")
        if not isinstance(page, dict) or not isinstance(page.get("records"), list):
            raise SpeechBlocked("缺少测试规则列表")
        rows = page["records"]
        if type(page.get("total")) is not int or page["total"] != len(rows) or len(rows) > 1:
            raise SpeechBlocked("测试规则查询结果不唯一或不完整")
        if not rows:
            return ""
        if not isinstance(rows[0], dict) or rows[0].get("content") != marker.text:
            raise SpeechBlocked("规则与本轮测试标记不一致")
        return _identifier(rows[0].get("id"))

    if lookup():
        raise SpeechBlocked("测试标记已存在，不操作已有规则")
    receipt.command_ms = time.time_ns() // 1_000_000
    checkpoint(receipt)
    try:
        call("add", {"content": marker.text})
        receipt.confirmed_ms = time.time_ns() // 1_000_000
        receipt.row_id = lookup()
        if not receipt.row_id:
            raise SpeechBlocked("未查到本轮测试规则")
        checkpoint(receipt)
        yield receipt
    finally:
        # Only compare and delete the exact newly created row. A response timeout may follow a commit.
        try:
            for attempt in range(3):
                try:
                    current = lookup()
                    if not current:
                        if not receipt.row_id and not attempt:
                            time.sleep(0.5)
                            continue
                        receipt.removed = True
                        break
                    if receipt.row_id and current != receipt.row_id:
                        raise SpeechBlocked("测试规则标识已改变，不能删除替换后的规则")
                    receipt.row_id = current
                    call("del", {"id": current})
                    if not lookup():
                        receipt.removed = True
                        break
                except SpeechBlocked:
                    if attempt == 2:
                        raise
                if attempt < 2:
                    time.sleep(0.5)
            if not receipt.removed:
                raise SpeechBlocked("本轮测试规则尚未确认清除")
        finally:
            checkpoint(receipt)
