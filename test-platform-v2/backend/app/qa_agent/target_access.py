"""Read-only network policy shared by onboarding and business observations."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable

from app.core.exceptions import APIException
from app.core.url_guard import assert_public_url, parse_http_url
from app.qa_agent.code_sandbox import SandboxHttpGuard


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
