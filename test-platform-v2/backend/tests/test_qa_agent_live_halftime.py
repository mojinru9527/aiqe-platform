"""Contract-only checks. No Test5 login, deployment or network access."""
from __future__ import annotations

from datetime import datetime, timedelta, UTC
from email.utils import format_datetime
from types import SimpleNamespace

import httpx
import pytest

from app.qa_agent.live_halftime import HalftimeBlocked, WebHalftimeWindow, close_web_halftime

MATCH = "x12345678901234"
NOW = datetime.now(UTC).replace(microsecond=0)


@pytest.mark.parametrize("match,seconds", [(MATCH + ",other", 60), ("", 60), (MATCH, 0), (MATCH, 301)])
def test_window_forbids_site_wide_and_unbounded_deployment(match, seconds):
    with pytest.raises(HalftimeBlocked):
        WebHalftimeWindow(match, 194, NOW, NOW + timedelta(seconds=seconds))


@pytest.mark.parametrize("scenario", [
    "ok", "wrong_host", "old", "missing", "another_campaign", "changed_nodes", "extra_game", "other_material",
    "wrong_account", "not_operator", "stale_lease", "wrong_game", "first_half", "near_end", "timer_absent",
    "no_clock", "denied", "ambiguous",
])
def test_close_only_the_intended_live_test5_campaign(scenario, monkeypatch):
    monkeypatch.setattr("app.qa_agent.live_halftime.time.time", lambda: NOW.timestamp())
    window = WebHalftimeWindow(MATCH, 194, NOW - timedelta(seconds=5), NOW + timedelta(seconds=90))
    spec = window.form()
    assert spec["matchIds"] == MATCH
    assert spec["displayPlatform"] == "H5,PC" and spec["sportType"] == "FOOTBALL"
    assert spec["nodes"] == "camel" and spec["adPositionId"] == "9"
    active = {
        **spec, "startDisplayTimeStr": spec["startDisplayTime"], "endDisplayTimeStr": spec["endDisplayTime"],
        "id": 102, "status": "START", "adPositionId": 9, "adMaterialId": 194, "canaryVal": 100.0,
    }
    previous = {"id": 101, "adPositionId": 9, "status": "END"}
    match = {"id": MATCH, "score": [MATCH, 3], "matchHalfAdsEndTime": int(NOW.timestamp()) + 500}
    if scenario == "another_campaign":
        previous["status"] = "START"
    elif scenario == "changed_nodes":
        active["nodes"] = "camel,app"
    elif scenario == "extra_game":
        active["matchIds"] += ",second"
    elif scenario == "other_material":
        active["adMaterialId"] = 195
    elif scenario == "wrong_game":
        match["id"] = "unrelated"
    elif scenario == "first_half":
        match["score"] = [MATCH, 2]
    elif scenario == "near_end":
        match["matchHalfAdsEndTime"] = int(NOW.timestamp()) + 1
    elif scenario == "timer_absent":
        del match["matchHalfAdsEndTime"]
    events = []

    def handle(request):
        path = request.url.path
        events.append(path.rsplit("/", 1)[-1])
        clock = {} if scenario == "no_clock" else {"date": format_datetime(NOW, usegmt=True)}
        if request.url.host == "admin.example.test":
            assert "accesstoken" not in request.headers and path == "/admin/AdActivity/query"
            data = {"records": [previous, active], "total": 3 if scenario == "missing" else 2}
        else:
            assert request.headers["uid"] == "61" and request.headers["accessToken"] == "private"
            if path.endswith("/isCamelAdmin"):
                data = scenario != "not_operator"
            else:
                assert request.method == "GET" and dict(request.url.params) == {"matchId": MATCH}
                if path.endswith("/detail_live"):
                    data = match
                else:
                    assert path.endswith("/closeHalfAds")
                    if scenario == "denied":
                        return httpx.Response(200, json={"code": 401, "data": None})
                    if scenario == "ambiguous":
                        return httpx.Response(200, json={"status": 200, "success": False})
                    data = True
        return httpx.Response(200, json={"status": 200, "data": data}, headers=clock)

    def guard():
        if scenario == "stale_lease" and "detail_live" in events:
            raise PermissionError("lost lease")

    operator = SimpleNamespace(uid="61", guard=guard, headers={
        "uid": "61", "accessToken": "private", "Device": "ANDROID" if scenario == "wrong_account" else "WEB",
        "node": "camel",
    })

    def close():
        host = "https://untrusted.invalid" if scenario == "wrong_host" else "https://admin.example.test"
        with (
            httpx.Client(base_url=host, transport=httpx.MockTransport(handle)) as admin,
            httpx.Client(base_url="https://api.example.test", transport=httpx.MockTransport(handle)) as api,
        ):
            return close_web_halftime(
                admin, api, operator, window, created_id=101 if scenario == "old" else 102, prior_ids={101},
            )

    if scenario == "ok":
        receipt = close()
        assert receipt["affirmative_data"] and "private" not in str(receipt)
        assert len(receipt["digests"]) == 4 and receipt["activity_id"] == 102
    else:
        with pytest.raises(PermissionError if scenario == "stale_lease" else HalftimeBlocked):
            close()
    assert events.count("closeHalfAds") == int(scenario in {"ok", "denied", "ambiguous"})
