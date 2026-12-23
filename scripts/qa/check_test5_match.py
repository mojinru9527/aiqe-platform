"""Check real Test5 football and ad preconditions. Optional read-only PC/H5 room re-entry.

This does not send chat, log in to an account, close an ad or verify an operator event.
Only counts, one-way references and platform status are returned. No messages or playback URLs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "test-platform-v2" / "backend"))

from app.qa_agent.ad_catalog import read_catalog
from app.core.target_env import default_pack_slug, realtime_host, target_api_url, target_web_url
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.risk_policy import _matches_denied_path, normalize_origin
from app.qa_agent.verification.checks import Unavailable
from app.qa_agent.verification.halftime_banner import HALFTIME_BANNER_PROBE

API = target_api_url()
WEB = target_web_url()
IM = "wss://" + realtime_host()
DETAIL = "/camel-service/ee/sports_live/football/match/detail_live"
STREAMS = "/camel-service/ee/sports_live/football/stream"
ANCHORS = "/camel-service/ee/sports_live/loadAnchorsByMatchId"
HOME = "/camel-service/ee/sports_live/home_match"
CATALOG = "/account-service/ee/ads/activity/get"
HISTORY = "/account-service/ee/client/getHistoryMessage"
CONFIG = "/konfi-service/web/getDataById"
ANONYMOUS = "/account-service/login/anonymous/web"
IDENTIFIER = re.compile(r"[a-zA-Z0-9_-]{5,48}")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _client(timeout: int) -> httpx.Client:
    return httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False)


def _checked(response: httpx.Response, limit: int) -> Any:
    if response.status_code != 200 or len(response.content) > limit:
        raise Unavailable("公开接口未返回完整的成功响应")
    try:
        value = response.json()
    except ValueError as exc:
        raise Unavailable("公开接口没有返回 JSON") from exc
    if (
        not isinstance(value, dict)
        or type(value.get("status")) is not int
        or value.get("status") != 200
        or value.get("success", True) is not True
        or type(value.get("code", 0)) is not int
        or value.get("code", 0) not in (0, 200)
    ):
        raise Unavailable("公开接口业务状态异常")
    return value.get("data")


def _active(data: Any, *, playing: bool = False) -> list[str]:
    if not isinstance(data, dict) or not isinstance(data.get("living_group"), list):
        raise Unavailable("未取得直播列表")
    result: list[str] = []
    phases = (2, 3, 4) if playing else (3,)
    for group in data["living_group"]:
        if not isinstance(group, dict) or not isinstance(group.get("match"), list):
            raise Unavailable("未取得直播分组")
        for item in group["match"]:
            if not isinstance(item, dict) or item.get("status_id") not in phases or item.get("is_blocked"):
                continue
            key = item.get("id")
            if isinstance(key, str) and IDENTIFIER.fullmatch(key) and key not in result:
                result.append(key)
    return result[:3]


def _stream_count(rows: Any, match_id: str) -> int:
    """Count stream entries without copying playback addresses or claiming decoded video."""
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not row
        or any(row[key] != match_id for key in ("matchId", "match_id") if key in row)
        for row in rows
    ):
        raise Unavailable("未取得有效的同场视频列表")
    return len(rows)


def _anchor_counts(response: httpx.Response, limit: int, match_id: str) -> dict[str, int]:
    """This endpoint returns code=0 and detail, unlike the football list with status=200 and data."""
    if response.status_code != 200 or len(response.content) > limit:
        raise Unavailable("主播查询未返回完整的成功响应")
    try:
        body = response.json()
    except ValueError as exc:
        raise Unavailable("主播查询未返回 JSON") from exc
    if (
        not isinstance(body, dict) or body.get("success") is not True
        or type(body.get("code")) is not int or body["code"] != 0
        or type(body.get("status", 200)) is not int or body.get("status", 200) != 200
    ):
        raise Unavailable("主播查询业务状态异常")
    detail = body.get("detail")
    if (
        not isinstance(detail, dict) or not isinstance(detail.get("anchorIds"), list)
        or any(detail[key] != match_id for key in ("matchId", "match_id") if key in detail)
        or any(type(value) not in (int, str) or not str(value).strip() for value in detail["anchorIds"])
    ):
        raise Unavailable("未取得同场主播列表")
    return {
        "anchor_count": len({str(value) for value in detail["anchorIds"]}),
        "anchor_stream_entries": _stream_count(detail.get("streams"), match_id),
    }


def _match(data: Any, match_id: str) -> dict[str, Any]:
    if not isinstance(data, dict) or data.get("id") != match_id:
        raise Unavailable("比赛详情没有回显目标比赛")
    score = data.get("score")
    if not isinstance(score, list) or len(score) < 2 or score[0] != match_id or type(score[1]) is not int:
        raise Unavailable("比分和比赛身份不一致")
    end = data.get("matchHalfAdsEndTime")
    if end is not None and (type(end) is not int or end < 0):
        raise Unavailable("未取得有效的中场广告计时字段")
    return {"match_id": match_id, "state": score[1], "halftime": score[1] == 3, "timer_epoch": end}


def _room_ref(body: Any) -> str | None:
    if not isinstance(body, dict) or set(body) != {"groupId"}:
        return None
    group = body["groupId"]
    if (
        type(group) not in (str, int)
        or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", str(group))
        or str(group).lower() in {"null", "undefined", "none", "0"}
    ):
        return None
    return hashlib.sha256(json.dumps([group], ensure_ascii=False).encode()).hexdigest()[:16]


def _valid_page(path: str, match_id: str) -> bool:
    return bool(
        IDENTIFIER.fullmatch(match_id)
        and re.fullmatch(
            rf"/football/match-[a-zA-Z0-9_-]{{1,180}}/live/{re.escape(match_id)}",
            path,
        )
    )


def _observe_room(path: str, match_id: str, device: str, boundary: Any) -> dict[str, Any]:
    """Only let the page establish its anonymous connection. Discard outbound WS data."""
    from playwright.sync_api import Error as BrowserError
    from playwright.sync_api import sync_playwright

    if device not in {"pc", "h5"} or not _valid_page(path, match_id):
        raise Unavailable("比赛页面路径与目标不符")
    history: list[dict[str, Any]] = []
    sockets: list[dict[str, bool]] = []
    views = []
    allowed_get = {"/account-service/ee/client/general", "/camel-service/ee/setting", DETAIL}
    allowed_post = {ANONYMOUS, CATALOG, CONFIG}.intersection(boundary.allowed_read_post_paths)

    def intercept(route: Any) -> None:
        req = route.request
        host = normalize_origin(req.url)
        part = urlsplit(req.url)
        permitted = False
        if host == WEB and req.method == "GET":
            permitted = (req.resource_type == "document" and part.path == path) or req.resource_type in {
                "script",
                "stylesheet",
                "font",
            }
        elif host == API:
            if req.method == "OPTIONS":
                permitted = part.path in (allowed_get | allowed_post | {HISTORY})
            elif req.method == "GET":
                permitted = part.path in allowed_get
            elif req.method == "POST":
                permitted = part.path in allowed_post
                if part.path == HISTORY and not part.query:
                    try:
                        permitted = bool(_room_ref(json.loads(req.post_data or "")))
                    except ValueError:
                        permitted = False
        if not permitted or _matches_denied_path(req.url, boundary.denied_paths):
            route.abort()
            return
        try:
            response = route.fetch(max_redirects=0, timeout=10000)
            if response.status in range(300, 400):
                route.abort()
                return
            if part.path == HISTORY and req.method == "POST":
                count = None
                body = response.body()
                if len(body) <= boundary.max_response_bytes:
                    try:
                        records = _checked(httpx.Response(response.status, content=body), boundary.max_response_bytes)
                        count = len(records) if isinstance(records, list) else None
                    except Unavailable:
                        count = None
                history.append({"room_ref": _room_ref(json.loads(req.post_data)), "message_count": count})
            route.fulfill(response=response)
        except BrowserError:
            route.abort()

    def connect(socket: Any) -> None:
        if normalize_origin(socket.url) == IM:
            socket.on_message(lambda _data: None)
            socket.connect_to_server()

    def track(socket: Any) -> None:
        if normalize_origin(socket.url) != IM:
            return
        record = {"login_observed": False, "closed": False}
        sockets.append(record)

        def frame(data: str | bytes) -> None:
            if len(data) > 65536:
                return
            try:
                payload = json.loads(data)
            except ValueError:
                return
            if isinstance(payload, dict) and payload.get("type") == "LoginSuccess":
                record["login_observed"] = True

        socket.on("framereceived", frame)
        socket.on("close", lambda *_: record.update(closed=True))

    mobile = device == "h5"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, timeout=15000)
        try:
            context = browser.new_context(
                viewport={"width": 390, "height": 844} if mobile else {"width": 1440, "height": 900},
                locale="en",
                is_mobile=mobile,
                has_touch=mobile,
                service_workers="block",
            )
            context.route("**/*", intercept)
            context.route_web_socket("**/*", connect)
            page = context.new_page()
            page.on("websocket", track)
            page.set_default_timeout(15000)
            for phase in ("initial", "reopened"):
                before, connections = len(history), len(sockets)
                response = (
                    page.goto(WEB + path, wait_until="domcontentloaded")
                    if phase == "initial"
                    else page.reload(wait_until="domcontentloaded")
                )
                if not response or response.status != 200 or page.url.split("?")[0] != WEB + path:
                    raise Unavailable("未能在相同站点重新进入目标比赛")
                for _ in range(24):
                    if len(history) > before and any(s["login_observed"] for s in sockets[connections:]):
                        break
                    page.wait_for_timeout(250)
                views.append(
                    {
                        "phase": phase,
                        "utc": _now(),
                        "history": history[before:],
                        "new_connection": any(s["login_observed"] for s in sockets[connections:]),
                        "chat_container": bool(page.locator('[class*="roomLiveChat"]:visible').count()),
                        # An anonymous room may only have the login prompt. Preserve that uncertainty.
                        "player_observation": page.evaluate(HALFTIME_BANNER_PROBE),
                    }
                )
            old_closed = bool(sockets and sockets[0]["closed"])
            page.close()
            context.unroute_all(behavior="wait")
            context.close()
        finally:
            browser.close()
    return {"device": device, "views": views, "first_socket_closed": old_closed}


def _same_room(rooms: list[dict[str, Any]]) -> bool:
    """Only compare transport and history reads, never infer a recall from an empty history."""
    if [room.get("device") for room in rooms] != ["pc", "h5"]:
        return False
    refs: set[str] = set()
    for room in rooms:
        views = room.get("views", [])
        if not room.get("first_socket_closed") or [v["phase"] for v in views] != ["initial", "reopened"]:
            return False
        for view in views:
            if not view["new_connection"] or not view["chat_container"] or not view["history"]:
                return False
            for row in view["history"]:
                if type(row["message_count"]) is not int or row["message_count"] < 0 or not row["room_ref"]:
                    return False
                refs.add(row["room_ref"])
    return len(refs) == 1


def observe(match_id: str, path: str, *, streams: bool = False, playing: bool = False) -> dict[str, Any]:
    pack = discover_packs()["demo-webapp"]
    env = pack.environments["test"]
    boundary = pack.target_boundary
    cfg = pack.suites["ads-compliance"].steps[0].patrol_config
    if (
        env.is_production
        or env.api_url != API
        or env.web_url != WEB
        or not cfg
        or not {API, WEB}.issubset(boundary.allowed_origins)
        or {API, WEB}.intersection(boundary.prod_origins)
        or CATALOG not in boundary.allowed_read_post_paths
        or (streams and any(_matches_denied_path(p, boundary.denied_paths) for p in (STREAMS, ANCHORS)))
        or any(_matches_denied_path(p, boundary.denied_paths) for p in (HOME, DETAIL, CATALOG))
    ):
        raise Unavailable("缺少 Test5 只读环境配置")
    if (match_id and not IDENTIFIER.fullmatch(match_id)) or (path and not _valid_page(path, match_id)):
        raise Unavailable("请使用同一场比赛的标识和相对路径")
    results = []
    with _client(12) as client:

        def fetch(endpoint: str, **params: str) -> Any:
            return _checked(
                client.get(API + endpoint, params=params, headers=boundary.default_headers), boundary.max_response_bytes
            )

        # The homepage can lag behind detail_live at the start of halftime.
        targets = [match_id] if match_id else _active(fetch(HOME), playing=playing)
        for mid in targets:
            result = _match(fetch(DETAIL, matchId=mid), mid)
            result["utc"] = _now()
            if streams:
                try:
                    result["stream_entries"] = _stream_count(fetch(STREAMS, matchId=mid), mid)
                except (httpx.HTTPError, Unavailable) as exc:
                    result["stream_entries"] = None
                    result["stream_lookup_error"] = type(exc).__name__
                try:
                    anchors = client.get(API + ANCHORS, params={"matchId": mid}, headers=boundary.default_headers)
                    result.update(_anchor_counts(anchors, boundary.max_response_bytes, mid))
                except (httpx.HTTPError, Unavailable) as exc:
                    result.update(anchor_count=None, anchor_stream_entries=None, anchor_lookup_error=type(exc).__name__)
            result["catalogs"] = []
            for platform in ("PC", "H5"):
                config = cfg.model_copy(deep=True)
                config.check_asset_urls = False
                config.ads_api_body = {
                    "displayPlatform": platform,
                    "displayPage": "MATCH",
                    "sportType": "football",
                    "matchId": mid,
                }
                catalog = read_catalog(config, API + CATALOG, API, boundary, {}, _client, 12)
                result["catalogs"].append(
                    {
                        "platform": platform,
                        "http": catalog.http_status,
                        "business": catalog.business_status,
                        "positions": catalog.positions,
                        "issues": catalog.unavailable,
                    }
                )
            if path:
                from playwright.sync_api import Error as BrowserError

                result["rooms"] = []
                for device in ("pc", "h5"):
                    try:
                        observation = _observe_room(path, mid, device, boundary)
                    except (BrowserError, Unavailable, OSError) as exc:
                        observation = {"device": device, "missing": type(exc).__name__}
                    result["rooms"].append(observation)
                result["same_room_reentry_observed"] = _same_room(result["rooms"])
                result["after"] = _match(fetch(DETAIL, matchId=mid), mid)
            result["both_catalogs_populated"] = all(
                entry["positions"] > 0 and not entry["issues"] for entry in result["catalogs"]
            )
            results.append(result)
    return {
        "observed_utc": _now(),
        "environment": "test5",
        "samples": results,
        "event_acceptance": "BLOCKED",
        "scope": "Only public preconditions. No operator action, message identity, ad material or recovery attestation.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test5", required=True, action="store_true")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--match-id", default="")
    group.add_argument("--active", action="store_true", help="inspect up to three current halftime matches")
    group.add_argument("--playing", action="store_true", help="include first and second halves, check up to three matches")
    parser.add_argument("--streams", action="store_true", help="count Test5 stream entries without requesting video")
    parser.add_argument("--web-path", default="", help="optional Test5 football live page path for --match-id")
    args = parser.parse_args()
    try:
        report = observe(args.match_id, args.web_path, streams=args.streams, playing=args.playing)
    except Unavailable as error:
        parser.error(str(error))
    except httpx.HTTPError:
        parser.error("Test5 比赛查询失败")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    # The public checks alone cannot attest a moderator or operator event.
    sys.exit(2)
