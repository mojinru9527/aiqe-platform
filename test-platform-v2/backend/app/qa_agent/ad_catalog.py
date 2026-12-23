"""Read a configured advertising catalog without following arbitrary links from it."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from app.qa_agent.risk_policy import _is_read_post_allowed, _matches_denied_path, normalize_origin
from app.qa_agent.schema import PatrolConfig, TargetBoundaryConfig


@dataclass
class Catalog:
    http_status: int | None = None
    business_status: int | None = None
    positions: int = 0
    checked: int = 0
    unavailable: list[str] = field(default_factory=list)
    broken: list[str] = field(default_factory=list)
    forbidden: list[str] = field(default_factory=list)


def _links(obj: Any) -> Iterator[str]:
    if isinstance(obj, dict):
        for value in obj.values():
            yield from _links(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _links(value)
    elif isinstance(obj, str):
        yield from re.findall(r"""https?://[^\s"'<>]+""", obj, re.I)


def _positions(response: httpx.Response, cfg: PatrolConfig, result: Catalog) -> dict | list:
    result.http_status = response.status_code
    if not response.is_success:
        result.unavailable.append(f"广告目录 HTTP {response.status_code}")
        return []
    body = response.json()
    if not isinstance(body, dict):
        result.unavailable.append("广告目录响应格式错误")
        return []
    status, code = body.get("status"), body.get("code")
    business = body.get("status", code)
    result.business_status = business if type(business) is int else None
    if (result.business_status is None or body.get("success", True) is not True
            or ("status" in body and (type(status) is not int or status != 200))
            or ("code" in body and (type(code) is not int or code not in (0, 200)))):
        result.unavailable.append("广告目录业务状态未通过")
        return []
    data = body.get("data")
    if not isinstance(data, dict) and any(k in cfg.ads_api_body for k in ("displayPage", "matchId")):
        result.unavailable.append("广告目录未确认本次页面或比赛")
        return []
    if isinstance(data, dict):
        for key in ("displayPage", "matchId"):
            if key in cfg.ads_api_body and data.get(key) != cfg.ads_api_body[key]:
                result.unavailable.append(f"广告目录未回传本次请求的 {key}")
                return []
        data = data.get("adPagePositionData")
    if not isinstance(data, (dict, list)) or not data:
        result.unavailable.append("缺少本次页面的广告位数据")
        return []
    result.positions = len(data)
    return data


def read_catalog(
    cfg: PatrolConfig, api_url: str, api_origin: str, boundary: TargetBoundaryConfig,
    headers: dict[str, str], factory: Callable[[int], httpx.Client], timeout: int,
) -> Catalog:
    result = Catalog()
    method = (cfg.ads_api_method or "POST").upper()
    if (not api_origin or normalize_origin(api_url) != api_origin
            or _matches_denied_path(api_url, boundary.denied_paths)
            or method not in {"GET", "POST"}
            or (method == "POST" and not _is_read_post_allowed(api_url, boundary.allowed_read_post_paths))):
        result.unavailable.append("广告目录未匹配当前环境的只读接口")
        return result
    request_headers = {**boundary.default_headers, **headers}
    if cfg.ads_device_header:
        request_headers[cfg.ads_device_header] = str(uuid4())
    try:
        with factory(timeout) as client:
            response = client.request(
                method, api_url, headers=request_headers, json=cfg.ads_api_body or {}, follow_redirects=False,
            )
            if len(response.content) > boundary.max_response_bytes:
                result.unavailable.append("广告目录超过读取上限")
                return result
            positions = _positions(response, cfg, result)
        links = set(_links(positions))
    except (httpx.HTTPError, ValueError, RecursionError) as exc:
        result.unavailable.append(f"广告目录读取失败 {type(exc).__name__}")
        return result

    for url in sorted(links):
        try:
            loc = urlsplit(url)
            host = (loc.hostname or "").lower()
        except ValueError:
            result.unavailable.append("素材链接格式错误")
            continue
        if any(host == d.lower() or host.endswith("." + d.lower()) for d in cfg.forbidden_domains):
            result.forbidden.append(host)
            continue
        if not cfg.check_asset_urls or not re.search(r"\.(png|jpe?g|webp|gif|svg)$", loc.path, re.I):
            continue
        if (loc.scheme != "https" or normalize_origin(url) not in cfg.ads_asset_origins
                or loc.username is not None or loc.password is not None
                or _matches_denied_path(url, boundary.denied_paths)):
            result.unavailable.append("素材地址超出允许范围")
            continue
        if result.checked >= 30:
            result.unavailable.append("素材数量超过单次检查上限")
            break
        result.checked += 1
        # Do not propagate the catalog's cookie jar, auth headers or query strings to evidence.
        label = f"{host}{loc.path}"
        try:
            with factory(8) as client:
                asset = client.head(url, follow_redirects=False)
            if asset.is_redirect:
                result.unavailable.append("素材重定向未验证")
            elif not asset.is_success:
                result.broken.append(f"{label} (HTTP {asset.status_code})")
        except httpx.HTTPError as exc:
            result.unavailable.append(f"素材未验证 {type(exc).__name__}")
    if cfg.check_asset_urls and not result.checked and not result.unavailable:
        result.unavailable.append("未取得可验证的广告素材")
    return result
