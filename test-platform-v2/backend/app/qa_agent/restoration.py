"""Account-scoped write compensation. Never toggle an existing favorite or a guessed key."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from collections.abc import Callable

import httpx

from app.qa_agent.pack_loader import interpolate, json_path_get, stable_digest
from app.qa_agent.risk_policy import _is_read_post_allowed, _matches_denied_path, normalize_origin
from app.qa_agent.schema import ProjectPackConfig, RestoreProbe, StepSpec


def is_mutation(pack: ProjectPackConfig, step: StepSpec) -> bool:
    method = step.method.upper()
    return (
        step.kind == "http"
        and method not in {"GET", "HEAD"}
        and not (method == "POST" and _is_read_post_allowed(step.url, pack.target_boundary.allowed_read_post_paths))
    )


def _key(value: Any) -> str:
    if type(value) not in (int, str) or not str(value).strip():
        raise ValueError("缺少明确变更键")
    return stable_digest(str(value))


@dataclass
class Recovery:
    probe: RestoreProbe
    profile: str
    initial: set[str] | None = None
    target_hash: str = ""
    attempted: bool = False
    verified: bool = False
    receipts: list[str] = field(default_factory=list)

    def snapshot(
        self,
        pack: ProjectPackConfig,
        env: dict[str, Any],
        auth: dict[str, str],
        factory: Callable[[int], httpx.Client],
    ) -> set[str]:
        spec = self.probe
        url = interpolate(spec.url, env_vars=env, runtime_vars={})
        profile = pack.auth_profiles[self.profile]
        base = env["admin_url"] if profile.kind == "cookie_state" else env["api_url"]
        boundary = pack.target_boundary
        if (
            normalize_origin(url) != normalize_origin(base)
            or normalize_origin(url) not in boundary.allowed_origins
            or normalize_origin(url) in boundary.prod_origins
            or _matches_denied_path(url, boundary.denied_paths)
            or (spec.method == "POST" and not _is_read_post_allowed(url, boundary.allowed_read_post_paths))
        ):
            raise ValueError("回读不在登记的只读范围")
        with factory(15) as client:
            resp = client.request(
                spec.method,
                url,
                params=spec.params,
                headers={**boundary.default_headers, **auth},
                follow_redirects=False,
            )
        if resp.status_code != 200 or len(resp.content) > boundary.max_response_bytes:
            raise ValueError("无法确认初态或恢复状态")
        payload = resp.json()
        if (
            not isinstance(payload, dict)
            or payload.get("code", 0) not in (0, 200)
            or payload.get("status", 200) != 200
            or payload.get("success") is False
        ):
            raise ValueError("回读业务状态失败")
        rows = json_path_get(payload, spec.path)
        if not isinstance(rows, list) or (spec.total_path and json_path_get(payload, spec.total_path) != len(rows)):
            raise ValueError("回读对象范围不完整")
        keys = {_key(json_path_get(item, spec.id_path) if spec.id_path else item) for item in rows}
        if len(keys) != len(rows):
            raise ValueError("回读对象键重复，无法验证原始状态")
        self.receipts.append(stable_digest(sorted(keys)))
        return keys

    def prepare(self, keys: set[str], params: dict[str, Any]) -> None:
        self.initial = keys
        if self.probe.created:
            if self.probe.key in params:
                raise ValueError("不能预设待创建对象的变更键")
        else:
            self.target_hash = _key(params.get(self.probe.key))
            if self.target_hash in keys:
                raise ValueError("目标已存在，禁止覆盖原状态")
        self.attempted = True

    def bind(self, extracted: dict[str, Any]) -> None:
        if self.probe.created:
            self.target_hash = _key(extracted.get(self.probe.key))
            if self.target_hash in (self.initial or set()):
                self.target_hash = ""
                raise ValueError("创建结果指向已存在对象")

    def should_compensate(self, current: set[str], params: dict[str, Any]) -> bool:
        if not self.target_hash or _key(params.get(self.probe.key)) != self.target_hash:
            raise ValueError("无法确认本轮变更对象")
        if self.target_hash not in current:
            if current != self.initial:
                raise ValueError("变更目标已不存在，但原集合未恢复")
            self.verified = True
            return False
        return True

    def summary(self) -> dict[str, Any]:
        return {
            "mutation": self.probe.mutation,
            "key_ref": self.target_hash[:16],
            "verified": self.verified,
            "snapshots": [digest[:16] for digest in self.receipts],
        }
