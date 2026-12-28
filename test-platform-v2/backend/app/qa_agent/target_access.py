"""Read-only network policy shared by onboarding and business observations."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
from collections.abc import Iterable

import httpx

from app.core.exceptions import APIException
from app.core.url_guard import assert_public_url, effective_port, parse_http_url, resolve_addresses
from app.qa_agent.code_sandbox import SandboxHttpGuard


def probe_url(base: str, path: str) -> str:
    from app.qa_agent.engine.evidence_policy import api_target

    if not path:
        return base
    if not re.fullmatch(r"/[a-zA-Z0-9_./~-]+", path) or "//" in path or ".." in path:
        raise APIException(code=422, msg="预检请使用契约中的相对路径", http_status=422)
    return api_target(base, path)


def _configured_ip(project: int, base: str) -> str:
    """Only operators can bind an exact HTTPS API base and project to a single internal IP."""
    try:
        conf = json.loads(os.getenv("QA_AGENT_TEST_API_PINS", "{}"))
        value = conf.get(str(project), {}).get(base)
        if value is None:
            return ""
        ip = ipaddress.ip_address(str(value))
        parts = parse_http_url(base)
        if (
            project > 0
            and parts.scheme == "https"
            and parts.hostname
            and re.fullmatch(r"[a-zA-Z0-9.-]+", parts.hostname)
            and re.search("[a-zA-Z]", parts.hostname)
            and not parts.query
            and not parts.fragment
            and not ip.is_loopback
            and any(
                ip in ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
            )
        ):
            return str(ip)
        raise ValueError("Invalid internal API binding")
    except (AttributeError, ValueError, TypeError) as exc:
        raise APIException(code=422, msg="请联系管理员核实内网 API 绑定", http_status=422) from exc


def api_pin_digest(project: int, base: str) -> str:
    ip = _configured_ip(project, base)
    return hashlib.sha256(f"{project}|{base}|{ip}".encode()).hexdigest() if ip else ""


def api_connection(
    url: str, guard: SandboxHttpGuard, project: int, base: str, pin: str, *, resolve: bool = True
) -> tuple[str, dict]:
    """Check the original origin and path. Dial the configured IP with the original TLS identity."""
    check_target(url, guard, resolve=resolve and not pin)
    if not pin:
        return url, {}
    ip = _configured_ip(project, base)
    parts = parse_http_url(base)
    host = parts.hostname
    original = httpx.URL(url)
    expected = httpx.URL(base)
    if (
        not host
        or not ip
        or pin != api_pin_digest(project, base)
        or original.scheme != expected.scheme
        or original.netloc != expected.netloc
        or (original.path != expected.path and not original.path.startswith(expected.path.rstrip("/") + "/"))
    ):
        raise APIException(code=422, msg="内网 API 绑定已变更，请重新授权", http_status=422)
    try:
        if resolve_addresses(host, effective_port(parts)) != {ipaddress.ip_address(ip)}:
            raise ValueError
    except ValueError as exc:
        raise APIException(code=422, msg="内网 API 解析与管理员绑定不符", http_status=422) from exc
    return str(original.copy_with(host=ip)), {
        "headers": {"Host": original.netloc.decode("ascii")},
        "extensions": {"sni_hostname": host},
    }


def explicit_hosts(urls: Iterable[str], authorized: bool) -> list[str]:
    """Consent applies only to the exact RFC1918 / loopback / ULA IP entered."""
    hosts: set[str] = set()
    for url in urls:
        if not url:
            continue
        try:
            parsed = parse_http_url(url)
        except ValueError as exc:
            raise APIException(code=422, msg="地址格式错误，请使用无凭证的 http/https 地址", http_status=422) from exc
        if not authorized:
            continue
        try:
            host = ipaddress.ip_address(parsed.hostname or "")
        except ValueError:
            continue
        if host.is_loopback or any(
            host in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
        ):
            hosts.add(f"{host}/{host.max_prefixlen}")
    return sorted(hosts)


def check_target(url: str, guard: SandboxHttpGuard, *, resolve: bool = True) -> None:
    """No DNS exception for hostnames. Even a private grant must pass the pack guard."""
    try:
        parsed = parse_http_url(url)
        guard.assert_allowed(url)
        if resolve:
            candidates = explicit_hosts([url], True)
            private = bool(set(candidates).intersection(guard.allow_private_cidrs))
            if not private and candidates:
                host = ipaddress.ip_address(parsed.hostname or "")
                private = any(host in ipaddress.ip_network(net, strict=False) for net in guard.allow_private_cidrs)
            assert_public_url(url, allow_private=private)
    except (ValueError, PermissionError) as exc:
        raise APIException(code=422, msg=f"TARGET_BLOCKED: {exc}", http_status=422) from exc


def onboarding_guard(urls: Iterable[str], allow_private: bool, denied_paths: Iterable[str] = ()) -> SandboxHttpGuard:
    targets = list(urls)
    return SandboxHttpGuard(
        allowed_origins=targets,
        allow_private_cidrs=explicit_hosts(targets, allow_private),
        denied_paths=list(denied_paths),
    )
