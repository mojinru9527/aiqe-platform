"""Test5 Web operator actions. Kept outside the read-only verification and NL dispatch paths."""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from app.core.target_env import target_admin_url, target_api_url
from app.qa_agent.live_moderation import AuthenticatedSpeaker

_ADMIN = target_admin_url()
_API = target_api_url()
_SPORT = "/camel-service/ee/sports_live/"
_FORMAT = "%Y-%m-%d %H:%M:%S"
_ZONE = timezone(timedelta(hours=8))


class HalftimeBlocked(RuntimeError):
    """The target, active window, operator or response was not verified."""


@dataclass(frozen=True)
class WebHalftimeWindow:
    """The operator must separately verify the selected Test5 material before creating the campaign."""

    match_id: str
    material_id: int
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if (
            not re.fullmatch(r"[a-z0-9]{12,22}", self.match_id)
            or type(self.material_id) is not int or self.material_id <= 0
            or self.start.tzinfo is None or self.end.tzinfo is None
            or not timedelta(seconds=1) <= self.end - self.start <= timedelta(minutes=5)
        ):
            raise HalftimeBlocked("只允许单场、限时的 Test5 足球中场活动")

    def form(self) -> dict[str, str]:
        return {
            "displayPlatform": "H5,PC", "displayPage": "MATCH", "sportType": "FOOTBALL",
            "activityCode": "", "adPositionId": "9", "matchIds": self.match_id,
            "displaySource": "material", "adMaterialId": str(self.material_id),
            "triggerCloseSeconds": "8", "displayWeight": "100", "canaryVal": "100",
            "rType": "1", "rSubType": "en", "rSubTypeGroup": "", "nodes": "camel",
            "startDisplayTime": self.start.astimezone(_ZONE).strftime(_FORMAT),
            "endDisplayTime": self.end.astimezone(_ZONE).strftime(_FORMAT),
        }

    def matches(self, row: dict[str, Any]) -> bool:
        expected = self.form()
        keys = (
            "displayPage", "sportType", "adPositionId", "matchIds", "displaySource", "adMaterialId",
            "triggerCloseSeconds", "rType", "rSubType", "nodes",
        )
        return (
            all(str(row.get(key)) == expected[key] for key in keys)
            and row.get("displayPlatform") in {"H5,PC", "PC,H5"}
            and row.get("startDisplayTimeStr") == expected["startDisplayTime"]
            and row.get("endDisplayTimeStr") == expected["endDisplayTime"]
            and row.get("canaryVal") == 100
        )


def _read(response: httpx.Response) -> Any:
    try:
        body = response.json()
    except ValueError:
        body = None
    if (
        response.status_code != 200 or not isinstance(body, dict)
        or not ({"status", "code"} & body.keys())
        or any(type(body[k]) is not int or body[k] not in (0, 200) for k in ("status", "code") if k in body)
        or body.get("success", True) is not True or body.get("data") is False
    ):
        raise HalftimeBlocked("Test5 请求未取得明确成功回执")
    return body.get("data")


def _clock(response: httpx.Response) -> datetime:
    try:
        server = parsedate_to_datetime(response.headers["date"])
        if server.tzinfo and abs(server.timestamp() - time.time()) < 60:
            return server
    except (ValueError, TypeError, KeyError, OverflowError):
        raise HalftimeBlocked("缺少有效的 Test5 服务器时间") from None
    raise HalftimeBlocked("无法确认 Test5 当前时间")


def close_web_halftime(
    admin: httpx.Client, api: httpx.Client, operator: AuthenticatedSpeaker, window: WebHalftimeWindow,
    *, created_id: int, prior_ids: set[int],
) -> dict[str, Any]:
    """Issue one manual close for our own window. Never treat the receipt as a playback verdict."""
    if (
        str(admin.base_url).rstrip("/") != _ADMIN or str(api.base_url).rstrip("/") != _API
        or admin.params or api.params or type(created_id) is not int or created_id <= 0 or created_id in prior_ids
    ):
        raise HalftimeBlocked("必须使用本轮 Test5 新增的单场活动")
    operator.guard()
    headers = httpx.Headers(operator.headers)
    if (
        not re.fullmatch(r"[1-9][0-9]{0,19}", operator.uid) or headers.get("uid") != operator.uid
        or not headers.get("accesstoken") or headers.get("device", "").upper() != "WEB"
        or headers.get("node") != "camel"
    ):
        raise HalftimeBlocked("主站运营用户身份未确认")
    role = api.post("/account-service/ee/client/isCamelAdmin", headers=headers, follow_redirects=False)
    if _read(role) is not True:
        raise HalftimeBlocked("缺少主站运营权限")
    listing = admin.post(
        "/admin/AdActivity/query", data={"current": "1", "size": "100", "adPositionId": "9"},
        headers={"X-Requested-With": "XMLHttpRequest"}, follow_redirects=False,
    )
    page = _read(listing)
    rows = page.get("records") if isinstance(page, dict) else None
    if (
        not isinstance(rows, list) or type(page.get("total")) is not int or page["total"] != len(rows)
        or any(not isinstance(r, dict) or r.get("adPositionId") != 9 or type(r.get("id")) is not int for r in rows)
        or {row["id"] for row in rows} != prior_ids | {created_id} or len(rows) != len(prior_ids) + 1
    ):
        raise HalftimeBlocked("中场广告清单不完整或发生了并发变更")
    active = [row for row in rows if row.get("status") != "END"]
    if (
        len(active) != 1 or active[0]["id"] != created_id or active[0].get("status") != "START"
        or not window.matches(active[0]) or not window.start <= _clock(listing) < window.end
    ):
        raise HalftimeBlocked("中场广告配置已变化或不在投放期内")
    query = {"matchId": window.match_id}
    live = api.get(_SPORT + "football/match/detail_live", headers=headers, params=query, follow_redirects=False)
    data = _read(live)
    score = data.get("score") if isinstance(data, dict) else None
    if (
        not isinstance(score, list) or len(score) < 2 or score[:2] != [window.match_id, 3]
        or data.get("id") != window.match_id or type(data.get("matchHalfAdsEndTime")) is not int
        or data["matchHalfAdsEndTime"] <= _clock(live).timestamp() + 3
        or _clock(live) + timedelta(seconds=3) >= window.end
    ):
        raise HalftimeBlocked("未进入目标比赛中场或已临近自然结束")
    operator.guard()
    requested = time.time_ns() // 1_000_000
    reply = api.get(_SPORT + "closeHalfAds", headers=headers, params=query, follow_redirects=False)
    ended = time.time_ns() // 1_000_000
    payload = _read(reply)
    return {
        "requested_ms": requested, "ack_ms": ended, "match_id": window.match_id,
        "activity_id": created_id, "timer_before": data["matchHalfAdsEndTime"],
        "http": reply.status_code, "affirmative_data": payload is True,
        "response_type": type(payload).__name__,
        "digests": [hashlib.sha256(r.content).hexdigest() for r in (role, listing, live, reply)],
    }
