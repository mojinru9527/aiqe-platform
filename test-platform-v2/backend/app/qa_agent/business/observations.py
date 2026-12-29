"""Bounded GET and visible DOM reads. Only the reviewed projection is retained."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, NoReturn
from urllib.parse import quote, urlsplit

import httpx

from app.core.exceptions import APIException
from app.qa_agent.business.contracts import FrozenPlan, Source
from app.qa_agent.business.evaluate import Missing, fields_used, project_row, read
from app.qa_agent.code_sandbox import build_guard_from_pack
from app.qa_agent.engine.evidence_policy import api_target
from app.qa_agent.pack_loader import resolve_secret_value, stable_digest
from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.schema import ProjectPackConfig
from app.qa_agent.target_access import api_connection

MAX_PAGES = 20
MAX_ROWS = 5000
MAX_REQUESTS = 100


def request_id(src: Source, params: dict) -> str:
    return stable_digest([src.channel, src.path, params])[:24]


def _materialize(src: Source, params: dict) -> tuple[str, dict]:
    path, query = src.path, {}
    for key, value in params.items():
        if (
            type(value) not in (int, str)
            or len(str(value)) > 150
            or not re.fullmatch(r"[\w.-]+", str(value))
            or ".." in str(value)
            or value == "."
        ):
            raise Missing(f"绑定值 {key} 无效")
        placeholder = "{" + key + "}"
        if placeholder in path:
            path = path.replace(placeholder, quote(str(value), safe=""))
        else:
            query[key] = value
    if "{" in path:
        raise Missing("存在未绑定的路径参数")
    return path, query


def _payload(data: Any, src: Source) -> Any:
    """Expand one declared group level. Missing groups or incomplete pages must not disappear."""
    if not src.rows or "[]." not in src.rows:
        return read(data, src.rows)
    prefix, path = src.rows.split("[].", 1)
    groups = read(data, prefix)
    if not isinstance(groups, list) or len(groups) > MAX_ROWS:
        raise Missing("分组不是有效集合或超过可核对上限")
    result: list[Any] = []
    subgroup = Source(name="group", path="/", rows=path, collection=True)
    for group in groups:
        if not isinstance(group, dict):
            raise Missing("分组应为对象")
        rows = read(group, path)
        if not isinstance(rows, list) or len(rows) + len(result) > MAX_ROWS:
            raise Missing("分组明细不是集合或超过可核对上限")
        # The outer pagination contract cannot advance a cursor in one subgroup.
        page: dict = {}
        for meta in _envelopes(group, subgroup):
            _check_metadata(meta, None, page, True)
        if page.get("total", len(rows)) != len(rows):
            raise Missing("分组记录总数不符")
        result.extend(rows)
    return result


def _project_body(plan: FrozenPlan, src: Source, fields: dict[str, set[str]], data: Any) -> list[dict]:
    payload = _payload(data, src)
    if src.collection:
        if not isinstance(payload, list):
            raise Missing(f"{src.rows or '$'} 不是预期的集合")
        raw = payload
    else:
        raw = [payload]
    if len(raw) > MAX_ROWS:
        raise Missing("记录超出可核对上限")
    result = []
    rule = plan.definition
    for row in raw:
        item = project_row(row, fields[src.name])
        if rule.lines and rule.sources[0].name == src.name:
            lines = read(row, rule.lines)
            if not isinstance(lines, list) or len(lines) > 100:
                raise Missing("明细不是有效集合或超过 100 行")
            item["__lines"] = [project_row(line, fields["line"]) for line in lines]
        result.append(item)
    return result


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Missing("响应中的 JSON 字段重复，无法确定真实值")
    return result


def _invalid_number(_: str) -> NoReturn:
    raise Missing("响应中包含无效数字")


class BusinessStatus(Missing):
    def __init__(self, code, trace=None):
        self.trace=trace
        self.code = code
        super().__init__("业务响应状态异常")


def _response(response: httpx.Response, limit: int, *, business_envelope: bool = False) -> tuple[Any, str, int]:
    if response.status_code != 200 or "content-range" in response.headers:
        raise Missing(f"只读请求没有完整成功（HTTP {response.status_code}）")
    if "json" not in response.headers.get("content-type", "").lower():
        raise Missing("返回内容不是 JSON")
    raw = bytearray()
    for part in response.iter_bytes():
        if len(raw) + len(part) > limit:
            raise Missing("响应超出容量，不能使用截断的数据")
        raw.extend(part)
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object, parse_float=Decimal, parse_constant=_invalid_number)
    except Missing:
        raise
    except (ValueError, RecursionError, InvalidOperation) as exc:
        raise Missing("响应不是完整的 JSON") from exc
    if isinstance(data, dict):
        if business_envelope:
            # A structured business code is more informative than the generic success flag.
            for name in ("code", "status"):
                code = data.get(name)
                if re.fullmatch(r"-?[0-9]{1,6}", str(code)) and str(code) not in ("0", "200"):
                    raise BusinessStatus(code,data.get("traceId"))
        if data.get("success") is False or data.get("ok") is False or data.get("error") or data.get("errors"):
            raise Missing("服务返回错误，无法验证业务字段")
        if any(data.get(k) is True for k in ("partial", "truncated", "is_truncated")):
            raise Missing("数据源标记为不完整")
        if (business_envelope or "data" in data or "message" in data) and any(
            str(data.get(k, "")).isdigit() and str(data[k]) not in ("0", "200") for k in ("code", "status")
        ):
            raise BusinessStatus(
                next(
                    data[k]
                    for k in ("code", "status")
                    if str(data.get(k, "")).isdigit() and str(data[k]) not in ("0", "200")
                )
            )
    return data, hashlib.sha256(raw).hexdigest(), len(raw)


def _envelopes(data: Any, src: Source) -> list[dict]:
    """Read pagination metadata on the declared paths, never inside individual rows."""
    if not isinstance(data, dict):
        return []
    containers = {id(data): data}
    if src.collection:
        for path in (src.rows, src.next_cursor, src.total, src.watermark):
            node = data
            for part in (path or "").split(".")[:-1]:
                child = node.get(part)
                if not isinstance(child, dict):
                    break
                containers[id(child)] = node = child
        for parent in list(containers.values()):
            for key in ("page", "meta", "pagination", "pageInfo"):
                child = parent.get(key)
                if isinstance(child, dict):
                    containers[id(child)] = child
    return list(containers.values())


def _check_metadata(meta: dict, cursor: int | str | None, packet: dict, infer_total: bool) -> None:
    if any(meta.get(k) is True for k in ("partial", "truncated", "is_truncated")):
        raise Missing("数据源标记为不完整")
    for key in ("has_more", "hasMore", "hasNextPage"):
        if key in meta and bool(meta[key]) != (cursor is not None):
            raise Missing("分页声明与实际游标不符")
    for key in ("next", "nextCursor", "next_cursor", "next_page"):
        value = meta.get(key)
        if value is not None and value != "" and value is not False and cursor is None:
            raise Missing("存在未读取的分页，请配置游标")
    if infer_total:
        for key in ("total", "totalCount", "total_count"):
            if key in meta:
                count = meta[key]
                if type(count) is not int or count < 0 or packet.get("total", count) != count:
                    raise Missing("分页总数无效或发生变化")
                packet["total"] = count


def _next_page(data: Any, src: Source, packet: dict) -> int | str | None:
    cursor = None
    if src.next_cursor:
        prefix, _, tail = src.next_cursor.rpartition(".")
        container = read(data, prefix)
        if not isinstance(container, dict) or tail not in container:
            raise Missing("缺少分页结束标志")
        cursor = container[tail]
        if cursor == "":
            cursor = None
        if cursor is not None and (type(cursor) not in (int, str) or len(str(cursor)) > 300):
            raise Missing("分页游标无效")
    for meta in _envelopes(data, src):
        _check_metadata(meta, cursor, packet, src.collection and not src.total)
    return cursor


class Collector:
    def __init__(
        self,
        pack: ProjectPackConfig,
        plan: FrozenPlan,
        *,
        factory=None,
        recorder=None,
        cancelled: Callable[[], bool] | None = None,
        progress: Callable[[dict], None] | None = None,
    ):
        self.pack = pack
        self.plan = plan
        self.env = pack.environments.get(plan.environment)
        self.guard = build_guard_from_pack(pack, plan.environment)
        self.fields = fields_used(plan.definition)
        if plan.origin == "sampled":
            for edge in plan.graph:
                for pair in edge["pending"]:
                    self.fields[edge["source"]].add(pair["field"])
                    self.fields["main"].add(pair["reference"].partition(".")[2])
        self.factory, self.recorder = factory, recorder
        self.cancelled, self.progress = cancelled, progress
        self.cache: dict[str, dict] = {}
        self.requests: dict[str, str] = {}
        self.byte_count = 0

    def _validate(self, url: str, *, api: bool = False) -> tuple[str, dict]:
        if (
            not self.env
            or self.env.is_production
            or self.plan.environment != "test"
            or normalize_origin(url) in {normalize_origin(u) for u in self.pack.target_boundary.prod_origins}
        ):
            raise Missing("仅允许在已授权的测试环境执行")
        if self.cancelled and self.cancelled():
            raise Missing("任务已取消")
        try:
            return api_connection(
                url,
                self.guard,
                self.plan.project_id,
                self.env.api_url,
                self.env.api_pin_digest if api else "",
                resolve=self.factory is None,
            )
        except APIException as exc:
            raise Missing("访问被目标范围或安全策略阻止") from exc

    def _headers(self, src: Source, url: str) -> dict[str, str]:
        if not src.auth_profile:
            return {}
        profile = self.pack.auth_profiles.get(src.auth_profile)
        if (
            not profile
            or profile.kind != "bearer"
            or profile.bound_origin != normalize_origin(url)
            or self.plan.environment not in profile.environments
        ):
            raise Missing(f"只读认证配置 {src.auth_profile} 未绑定该目标")
        name = profile.secret_ref.removeprefix("${SECRET:").removesuffix("}")
        if name not in profile._encrypted_secrets:
            raise Missing("请先配置本项目的只读凭证")
        token = resolve_secret_value(name, ciphertexts=profile._encrypted_secrets)
        if not token or "\n" in token or "\r" in token:
            raise Missing("只读凭证无效")
        if self.recorder is not None:
            self.recorder.secrets.append(token)
        return {"Authorization": "Bearer " + token}

    def __call__(self, src: Source, params: dict) -> dict:
        key = request_id(src, params)
        if key in self.cache:
            return self.cache[key]
        path, query = _materialize(src, params)
        if self.env is None:
            raise Missing("没有可用测试环境")
        base = {
            "api": self.env.api_url,
            "web": self.env.web_url,
            "h5": self.env.extra_urls.get("h5_url"),
            "admin": self.env.admin_url,
        }.get(src.channel)
        if not base:
            raise Missing(f"缺少 {src.channel} 测试入口")
        url = api_target(base, path) if src.channel == "api" else normalize_origin(base) + path
        if src.channel != "api":
            self._validate(url)
        packet = {
            "id": key,
            "name": src.name,
            "path": path,
            "channel": src.channel,
            "params": params,
            "captured_at": datetime.now(UTC).isoformat(),
            "rows": [],
            "pages": [],
        }
        if self.progress:
            self.progress({"source": src.name, "channel": src.channel, "path": path})
        try:
            if src.channel == "api":
                self._api(src, packet, url, query)
            else:
                self._track(src, url, query)
                self._page(src, packet, str(httpx.URL(url, params=query)))
        except Missing as exc:
            packet["error"] = str(exc)
        except (httpx.HTTPError, ValueError, OSError) as exc:
            packet["error"] = f"读取异常（{type(exc).__name__}）"
        self.cache[key] = packet
        return packet

    def _track(self, src: Source, url: str, params: dict) -> None:
        key = stable_digest([url.rstrip("/"), {k: str(v) for k, v in params.items()}])
        if key in self.requests and self.requests[key] != src.name:
            raise Missing("相同请求不能重复作为独立证据")
        if len(self.requests) >= MAX_REQUESTS:
            raise Missing(f"超过 {MAX_REQUESTS} 次只读请求上限")
        self.requests[key] = src.name

    def _api(self, src: Source, packet: dict, url: str, query: dict) -> None:
        cursors = set()
        cap = self.pack.target_boundary.max_response_bytes
        with self.factory(12) if self.factory else httpx.Client(timeout=12, trust_env=False) as client:
            for _ in range(MAX_PAGES):
                target, options = self._validate(url, api=True)
                headers = self._headers(src, url)
                self._track(src, url, query)
                request_headers = {**headers, **options.pop("headers", {})}
                with client.stream(
                    "GET", target, headers=request_headers, params=query, follow_redirects=False, **options
                ) as response:
                    data, digest, size = _response(response, min(cap, 16 * 1024 * 1024 - self.byte_count))
                self.byte_count += size
                rows = _project_body(self.plan, src, self.fields, data)
                packet["pages"].append({"sha256": digest, "bytes": size, "rows": len(rows), "status": 200})
                packet["rows"].extend(rows)
                if len(packet["rows"]) > MAX_ROWS:
                    raise Missing(f"超过 {MAX_ROWS} 条记录，不能断言结果完整")
                for k, path in (("watermark", src.watermark), ("total", src.total)):
                    if path:
                        value = read(data, path)
                        if k in packet and packet[k] != value:
                            raise Missing("分页期间快照或总数变化")
                        if (k == "total" and type(value) is not int) or (
                            k == "watermark" and not isinstance(value, str)
                        ):
                            raise Missing(f"{path} 数据类型错误")
                        packet[k] = value
                cursor = _next_page(data, src, packet)
                if cursor is None:
                    break
                if not src.cursor_param or str(cursor) in cursors:
                    raise Missing("分页游标无效或发生循环")
                cursors.add(str(cursor))
                query[src.cursor_param] = str(cursor)
            else:
                raise Missing(f"超过 {MAX_PAGES} 页，未验证到末页")
        if "total" in packet and packet["total"] != len(packet["rows"]):
            raise Missing("完整条数核对失败")

    def _page(self, src: Source, packet: dict, url: str) -> None:
        """Read only visible, unique DOM evidence on the exact declared origin."""
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as api:
                browser = api.chromium.launch(headless=True)
                try:
                    mobile = src.channel == "h5"
                    ctx = browser.new_context(
                        service_workers="block",
                        is_mobile=mobile,
                        has_touch=mobile,
                        viewport={"width": 390, "height": 844} if mobile else {"width": 1280, "height": 840},
                    )

                    def intercept(route):
                        request = route.request
                        if request.method not in ("HEAD", "OPTIONS", "GET") or normalize_origin(
                            request.url
                        ) != normalize_origin(url):
                            return route.abort()
                        try:
                            self._validate(request.url)
                        except Missing:
                            return route.abort()
                        route.continue_()

                    ctx.route("**/*", intercept)
                    if hasattr(ctx, "route_web_socket"):
                        ctx.route_web_socket("**/*", lambda ws: ws.close())
                    page = ctx.new_page()
                    page.set_default_timeout(5000)
                    response = page.goto(url, wait_until="domcontentloaded", timeout=12000)
                    if (
                        not response
                        or response.status != 200
                        or urlsplit(page.url).path != urlsplit(url).path
                        or normalize_origin(page.url) != normalize_origin(url)
                    ):
                        raise Missing(f"{src.channel} 页面未正确加载")
                    observed = {}
                    for attr, selector in src.selectors.items():
                        element = page.locator(selector)
                        element.wait_for(state="visible")
                        if element.count() != 1:
                            raise Missing(f"页面字段定位不唯一 {attr}")
                        text = element.inner_text().strip()
                        if not text or len(text) > 500:
                            raise Missing(f"页面字段缺失或内容过长 {attr}")
                        observed[attr] = text
                    packet["rows"].append(observed)
                    packet["pages"].append(
                        {
                            "status": response.status,
                            "sha256": stable_digest(observed),
                            "viewport": page.viewport_size,
                            "selectors": src.selectors,
                        }
                    )
                    if self.recorder:
                        saved = self.recorder.save_bytes(
                            src.name, "visible.png", "screenshot", "image/png", page.screenshot()
                        )
                        packet["screenshot"] = saved["id"]
                finally:
                    browser.close()
        except Missing:
            raise
        except Exception as exc:
            raise Missing(f"浏览器读取 {src.name} 失败（{type(exc).__name__}）") from exc


def replay_reader(snapshot: dict[str, dict]) -> Callable:
    def recorded(src: Source, params: dict) -> dict:
        key = request_id(src, params)
        packet = snapshot.get(key)
        if not packet or packet.get("name") != src.name or packet.get("id") != key or packet.get("params") != params:
            raise Missing("历史证据没有覆盖该来源和参数，请重新执行")
        return packet

    return recorded
