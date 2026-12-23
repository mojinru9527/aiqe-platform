"""Project-scoped, read-only evidence templates. User inputs can only supply object keys."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from threading import Lock
from typing import Any
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx

from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.verification.checks import Unavailable, now_ms

Reader = Callable[[str, dict[str, str]], dict[str, Any]]
SOURCES = frozenset({"event", "device", "konfi", "db", "log"})
_CLIENTS = {"pc", "h5", "android", "ios"}
WEB_CLIENTS = frozenset({"pc", "h5"})
APP_CLIENTS = frozenset({"android", "ios"})
CHAT_FIELDS = (
    "event_id", "room_id", "message_id", "control_room_id", "control_message_id",
    "form_key", "config_version", "channel", "locale", "user_alias", "trace_id", "service",
)


def names(raw: Any, default: list[str], *, maximum: int = 9) -> list[str]:
    if raw is None:
        return list(default)
    values = [raw] if isinstance(raw, str) else raw
    if (
        not isinstance(values, list)
        or not 1 <= len(values) <= maximum
        or not all(isinstance(v, str) and 0 < len(v.strip()) <= 100 for v in values)
    ):
        raise Unavailable("目标列表为空或格式不正确")
    return list(dict.fromkeys(v.strip().lower() for v in values))


def clients_for(params: dict[str, Any], *, multiple: bool = False) -> list[str]:
    clients = names(params.get("clients"), ["pc", "h5"], maximum=4)
    if not set(clients).issubset(_CLIENTS):
        raise Unavailable("仅支持 PC、H5、Android 和 iOS，不能替换所选端")
    if multiple and len(clients) < 2:
        raise Unavailable("该场景需要至少两名独立观察者")
    return clients


def object_keys(params: dict[str, Any], *fields: str) -> dict[str, str]:
    result: dict[str, str] = {}
    missing = []
    for name in fields:
        value = params.get(name)
        if type(value) not in (str, int) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", str(value)):
            missing.append(name)
        else:
            result[name] = str(value)
    if missing:
        raise Unavailable(f"需提供目标标识 {', '.join(missing)}")
    return result


def configured_reader(project_id: int, pack: str, environment: str) -> Reader:
    """Each integration points to a fixed summary endpoint managed by the operator."""

    def read(source: str, scope: dict[str, str]) -> dict[str, Any]:
        try:
            registry = json.loads(os.environ.get("QA_AGENT_EVIDENCE_REGISTRY_JSON", "{}"))
            project = registry[f"{project_id}/{pack}/{environment}"]
            account_scope = scope.get("account_scope")
            if account_scope == "app":
                # App identity, moderation, rooms and optional reconciliation use separate credentials.
                project = project["app"]
            elif account_scope == "web":
                project = project.get("web", project)
            elif account_scope is not None:
                raise ValueError
            endpoint = project[source]
            url, token_key = endpoint["url"], endpoint["token_env"]
            parsed = urlsplit(url)
            if (
                source not in SOURCES
                or not project_id
                or environment != "test"
                or parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
                or not re.fullmatch(r"QA_AGENT_EVIDENCE_[A-Z0-9_]+", token_key)
            ):
                raise ValueError
            token = os.environ[token_key]
            if not token:
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise Unavailable(f"未配置该项目与环境的 {source} 只读取证授权") from exc
        with httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as client:
            response = client.get(url, params=scope, headers={"Authorization": f"Bearer {token}"})
        if response.status_code != 200 or len(response.content) > 32768:
            raise Unavailable(f"{source} 暂无可用汇总")
        return response.json()

    return read


@dataclass(frozen=True)
class Evidence:
    run_id: str
    project_id: int
    pack: str
    environment: str
    started_ms: int
    reader: Reader
    _refs: set[str] = field(default_factory=set, init=False, compare=False)
    _lock: Lock = field(default_factory=Lock, init=False, compare=False)

    def get(self, source: str, role: str, target: dict[str, str]) -> dict[str, Any]:
        scope = {
            **target,
            "run_id": self.run_id,
            "project_id": str(self.project_id),
            "pack": self.pack,
            "environment": self.environment,
            "source": source,
            "role": role,
        }
        payload = self.reader(source, scope.copy())
        if not isinstance(payload, dict) or payload.get("scope") != scope:
            raise Unavailable("取证对象、角色或本次运行不匹配")
        at = payload.get("observed_ms")
        if type(at) is not int or not self.started_ms <= at <= now_ms():
            raise Unavailable("观察时间缺失或不在本次运行内")
        data = payload.get("summary")
        if isinstance(data, dict) and "account_scope" in target:
            if data.get("account_scope", target["account_scope"]) != target["account_scope"]:
                raise Unavailable("取证账号体系与本次聊天室不符")
        version, ref = payload.get("service_version"), payload.get("ref")
        if (
            not isinstance(data, dict)
            or not isinstance(ref, str)
            or not ref.strip()
            or not isinstance(version, str)
            or not version.strip()
            or payload.get("complete") is not True
        ):
            raise Unavailable("汇总不完整或缺少服务版本和证据引用")
        ref_hash = stable_digest(ref.strip())[:16]
        with self._lock:
            if ref_hash in self._refs:
                raise Unavailable("不可复用同一份观察作为不同来源或设备的证据")
            self._refs.add(ref_hash)
        return {
            **data,
            "observed_ms": at,
            "source_ref": ref_hash,
            "version_ref": stable_digest(version)[:16],
        }
