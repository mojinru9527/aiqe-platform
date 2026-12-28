"""Bind a task to the original question. Transport evidence has a narrow scope."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

# Reject leftover business clauses. A mention of "首页" in a product requirement
# is not permission to replace that requirement with a reachability check.
_PROBE_WORDS = re.compile(
    r"只读|请|帮我|帮忙|仅|只|一下|验证|检查|核验|核对|测试|探测|检测|访问|进行|确认|"
    r"当前|目标|项目|网站|站点|服务|网页|页面|首页|主页|入口|根地址|接口|环境|地址|响应|健康|"
    r"可用性?|连通性?|可达性?|通不通|能否打开|能打开|是否|正常|成功|状态码|状态|安全头|响应头|"
    r"冒烟|基线|巡检|探活|排查|安全|有无|缺失|耗时|泄露|信息|敏感|及|和|并|与|的|"
    r"(?<![a-z])(?:https?|web|api|pc|check|test|health|healthcheck|smoke|probe|ping|homepage|home|page|"
    r"reachability|connectivity|headers?|status|security|and|root|nosniff|hsts|x-content-type-options)(?![a-z])|"
    r"[\s。，、！？,.?!/，+·：:()（）-]+",
    re.IGNORECASE,
)
_PROBE_TARGET = re.compile(
    r"首页|主页|入口|根地址|连通|可达|探活|健康|冒烟|通不通|可用性?|响应头|安全头|"
    r"(?<![a-z])(?:health(?:check)?|smoke|ping|home(?:page)?|reachability|connectivity|headers?|nosniff|hsts)(?![a-z])",
    re.IGNORECASE,
)


def is_probe(instruction: str) -> bool:
    return bool(_PROBE_TARGET.search(instruction)) and not _PROBE_WORDS.sub("", instruction)


def transport_question(instruction: str) -> bool:
    """A specific endpoint health question can be answered by its own observed response."""
    device = re.sub(r"(?i)android|iphone|ios|chrome|pc|h5|安卓|真机|打开|用", "", instruction)
    return is_probe(instruction) or is_probe(device) or bool(re.fullmatch(
        r"(?:请|帮我|只读|核验|检查|验证|查询|管理后台|后台|登录|用户端|读取|接口|服务|响应|是否|的|返回|成功|正常|可用|\s|[。？?])+",
        instruction,
    ) and "接口" in instruction and re.search("成功|可用|正常", instruction))


def api_target(base: str, path: str) -> str:
    """Join a catalog path without duplicating a server's existing base path."""
    if path.startswith(("http://", "https://")):
        return path
    prefix = urlsplit(base).path.rstrip("/")
    suffix = "/" + path.lstrip("/")
    if prefix and (suffix == prefix or suffix.startswith(prefix + "/") or suffix.startswith(prefix + "?")):
        suffix = suffix[len(prefix):]
    return base.rstrip("/") + suffix


def response_rejected(data: object) -> bool:
    """Only interpret explicit envelope flags and numeric status codes as transport errors."""
    if not isinstance(data, dict):
        return False
    if data.get("success") is False:
        return True
    return any(
        (type(value) is int or (isinstance(value, str) and value.isdecimal())) and str(value) not in ("0", "200")
        for value in (data.get("code"), data.get("status"))
    )


def status_only(text: str, paths=(), expected_status=None) -> bool:
    """Can the complete requirement be established by HTTP status alone?"""
    if not text.strip():
        return False
    remaining = text.strip()
    for path in sorted(set(paths), key=len, reverse=True):
        if re.fullmatch(r"/[a-zA-Z0-9_./:-]+", path):
            remaining = remaining.replace(path, " 接口 ")
    if re.search(r"响应头|安全头|敏感|泄露|安全|耗时|速度|头部|headers?|hsts|nosniff", remaining, re.I):
        return False
    if expected_status is not None:
        if type(expected_status) is not int or not 100 <= expected_status < 600:
            return False
        remaining = re.sub(rf"(?<!\d){expected_status}(?!\d)", "可达", remaining)
    if not re.search(r"首页|主页|可达|可用|健康|连通|通不通|成功|正常|打开|探活|冒烟|health|ping|reachability|reachable|connectivity", remaining, re.I):
        return False
    remaining = re.sub(r"\b(?:GET|HEAD|OPTIONS|reachable|endpoint|endpoints)\b|应当|应该|必须|应|返回|为|等于|能否|打开|访问", "", remaining, flags=re.I)
    return not _PROBE_WORDS.sub("", remaining)
