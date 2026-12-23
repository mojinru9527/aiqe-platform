"""Public-only helpers must not manufacture an admin or native acceptance result."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

import httpx
import pytest

from app.qa_agent.verification.checks import Unavailable
from app.qa_agent.verification.news import VISIBLE_LIST, aggregate_query_body, read_page

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "qa"
SAMPLE = {
    "id": "row-2",
    "groupId": "translation",
    "news_id": "key-with-hyphen",
    "sport_live_news_title": "Some News",
    "sport_live_news_show": 1,
    "audit_status": 1,
    "language": 0,
    "sportType": "basketball",
    "nodes": ["camel", "bball1"],
    "publishTime": "2026-11-25 17:32:47",
}


@pytest.fixture
def script(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    return lambda name: runpy.run_path(str(SCRIPTS / f"check_{name}.py"))


@pytest.mark.parametrize(
    "contradiction",
    [
        {"success": False},
        {"status": 200.0},
        {"code": 403},
        {"code": False},
        {"status": 401},
    ],
)
def test_conflicting_response_cannot_prove_hidden(contradiction):
    data = {"current": 1, "size": 15, "total": 0, "records": []}
    with pytest.raises(Unavailable):
        read_page(httpx.Response(200, json={"status": 200, "data": data, **contradiction}), 4096, size=15)


def test_html_filters_same_site_and_preserves_order(script):
    parser = script("news_first_paint")["_ArticleLinks"]("https://site.invalid/q/news")
    parser.feed("""
    <html lang='en'><a href='https://other.invalid/q/news/detail/foreign'></a>
    <a href='//site.invalid/q/news/detail/a%2Bb/'></a>
    <a href='http://site.invalid/q/news/detail/mixed'></a>
    <script>"<a href='/q/news/detail/not-a-link'>"</script>
    <a href='/q/news/detail/second?source=public'></a>
    <a href='/q/news/detail/a+b#copy'></a>
    </html>""")
    parser.close()
    assert parser.language == "en" and parser.keys == ["a+b", "second"]
    assert [q["key"] for q in aggregate_query_body("0")["queryList"]] == ["language"]


@pytest.mark.parametrize(
    "site,expected,visible",
    [
        ("g3_tv", "MIXED_SPORTS", [True, True, False]),
        ("bball1", "NO_MIX_DETECTED", [True]),
        ("to_camel3", "NODE_MISMATCH", [True]),
    ],
)
def test_exact_public_diagnostic_tracks_every_phase(script, monkeypatch, site, expected, visible):
    probe = script("news_first_paint")["diagnose"]
    factory = httpx.Client
    hit = {"key": SAMPLE["news_id"], "title": SAMPLE["sport_live_news_title"]}
    fb = {"key": "another", "title": "Football"}
    other = {**SAMPLE, "news_id": fb["key"], "sportType": "football"}
    calls = []

    def handle(req):
        assert req.url.host.endswith(".example.test") and "cookie" not in req.headers
        if req.method == "GET":
            html = f"""<html lang='en'><a href='/q/news/detail/another'></a>
                       <a href='/q/news/detail/{hit["key"]}'></a></html>"""
            return httpx.Response(200, text=html)
        assert req.url.path == VISIBLE_LIST and req.headers["device"] == "WEB"
        filters = {q["key"]: q["value1"] for q in json.loads(req.content)["queryList"]}
        calls.append(filters)
        rows = [r for r in [other, SAMPLE] if all(str(r[k]) == v for k, v in filters.items())]
        return httpx.Response(
            200,
            json={
                "status": 200,
                "data": {"current": 1, "size": 15, "total": len(rows), "records": rows},
            },
        )

    def browser(url, *, client, sports, **kwargs):
        views = []
        for i, (phase, shown) in enumerate(zip(["initial", "switched", "returned"], visible, strict=False)):
            links = [] if sports[i % len(sports)] == "basketball" else [fb]
            views.append(
                {
                    "phase": phase,
                    "links": links + ([hit] if shown else []),
                    "sport": sports[i % len(sports)],
                    "url": url,
                    "client": client,
                    "locale": "en",
                    "empty": False,
                }
            )
        return {"views": views}

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: factory(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setitem(probe.__globals__, "visit_news", browser)
    result = probe(site, news_id=hit["key"], compare_html=True, serial=True)
    assert result["status"] == expected
    assert [v["target_visible"] for v in result["observations"]] == visible * 2
    assert result["html"]["same_order_as_unfiltered"] and not result["html"]["same_order_as_filtered"]
    assert result["exact_public"]["requested_node_in_record"] is (site != "to_camel3")
    assert {f["sportType"] for f in calls if f.get("news_id") == hit["key"]} == {"football", "basketball"}
    assert hit["title"] not in json.dumps(result)


def test_diagnostic_does_not_trust_default_or_unfiltered_result(script):
    fn = script("news_first_paint")["_target_sample"]
    with pytest.raises(Unavailable):
        fn(lambda *_: {"keys": {"unrelated"}, "total": 1}, "target", "camel")
    with pytest.raises(Unavailable):
        fn(lambda *_: {"keys": {"target"}, "total": 2}, "target", "camel")


def android_tree():
    attrs = 'package="com.example.demoapp" password="false" bounds="[0,0][250,140]"'
    return f"""<hierarchy><node {attrs} text="News"/><node {attrs} text="All"/>
        <node {attrs} clickable="true" content-desc="Some   News, 2026-11-25, 5">
        <node {attrs} text="Some News"/><node {attrs} text="2026-11-25"/>
        </node></hierarchy>dumped"""


@pytest.mark.parametrize(
    "old,new",
    [
        ("com.example.demoapp", "other.android"),
        ('password="false"', 'password="true"'),
        ('text="All"', 'text="Other"'),
        ("[250,140]", "[0,140]"),
        ('text="Some News"', 'text="Different"'),
        ('clickable="true"', 'clickable="true" visible-to-user="false"'),
        ("</hierarchy>", ""),
    ],
)
def test_android_requires_visible_independent_card_evidence(script, old, new):
    with pytest.raises(Unavailable):
        script("android_news")["_read_cards"](android_tree().replace(old, new).encode())


def test_android_requires_complete_distinct_fresh_ordered_list(script):
    module = script("android_news")
    cards = module["_read_cards"](android_tree().encode())
    assert cards == [("Some News", "2026-11-25")]
    compare = module["compare"]
    row = {**SAMPLE, "nodes": ["app"]}
    other = {**row, "news_id": "second", "sport_live_news_title": "Second"}
    assert compare([row], 1, cards, "app")["status"] == "SAME_VISIBLE_LIST"
    assert compare([row, other], 2, cards, "app")["status"] == "INCOMPLETE"
    assert compare([row, other], 2, [("Second", "2026-11-25"), *cards], "app")["status"] == "DIFFERENT_VISIBLE_LIST"
    for rows, labels in (([row, row], cards), ([row], cards * 2), ([SAMPLE], cards)):
        with pytest.raises(Unavailable):
            compare(rows, len(rows), labels, "app")


def test_android_does_not_read_another_foreground_app(script, monkeypatch):
    probe = script("android_news")["observe"]
    calls = []

    def adb(*args):
        calls.append(args)
        return b"mCurrentFocus=Window{unique u0 other.app/.Home}"

    monkeypatch.setitem(probe.__globals__, "_adb", adb)
    with pytest.raises(Unavailable):
        probe()
    assert calls == [("shell", "dumpsys", "window")]


def test_live_path_and_room_identity_are_scoped_and_not_logged(script):
    probe = script("test5_match")
    valid = probe["_valid_page"]
    path = "/football/match-home-vs-away/live/game-5"
    assert valid(path, "game-5")
    for invalid in (path + "?jump=1", "//example.invalid" + path, path + "/other", path.replace("home", "../a")):
        assert not valid(invalid, "game-5")
    assert not valid(path, "game-6")
    ref = probe["_room_ref"]
    assert ref({"groupId": "game-5"}) and "game-5" not in ref({"groupId": "game-5"})
    for body in ({"groupId": "x", "text": "not read"}, {}, {"groupId": False}, {"groupId": "null"}):
        assert ref(body) is None


def test_public_match_lookup_is_bounded_and_rejects_mismatched_ids(script):
    probe = script("test5_match")
    group = [{"status_id": 3, "id": f"game-{i}"} for i in range(7)]
    group[0]["is_blocked"] = True
    group[1]["status_id"] = 4
    group[2]["id"] = "https://not-allowed.invalid"
    assert probe["_active"]({"living_group": [{"match": group}]}) == ["game-3", "game-4", "game-5"]
    info = {"id": "game-3", "score": ["game-3", 3], "matchHalfAdsEndTime": 12345}
    assert probe["_match"](info, "game-3")["halftime"]
    for invalid in ({"id": "game-4"}, {"score": ["game-4", 3]}, {"score": []}, {"matchHalfAdsEndTime": True}):
        with pytest.raises(Unavailable):
            probe["_match"]({**info, **invalid}, "game-3")


def test_room_reentry_requires_two_distinct_connections_and_valid_same_room_history(script):
    probe = script("test5_match")
    rooms = [
        {
            "device": device,
            "first_socket_closed": True,
            "views": [
                {
                    "phase": phase,
                    "new_connection": True,
                    "chat_container": True,
                    "history": [{"room_ref": "same", "message_count": 0}],
                }
                for phase in ("initial", "reopened")
            ],
        }
        for device in ("pc", "h5")
    ]
    same_room = probe["_same_room"]
    assert same_room(rooms)
    assert not same_room(rooms[:1]) and not same_room([rooms[0], rooms[0]])
    assert not same_room([rooms[0], {**rooms[1], "first_socket_closed": False}])
    last = rooms[1]["views"][1]
    for history in ([], [{"room_ref": "other", "message_count": 0}], [{"room_ref": "same", "message_count": None}]):
        last["history"] = history
        assert not same_room(rooms)


def test_timer_and_populated_catalog_are_never_evidence_of_an_operator_close(script, monkeypatch):
    probe = script("test5_match")
    posts = []

    def handler(request):
        assert request.url.host == "api.example.test"
        if request.method == "GET":
            assert request.url.path == probe["DETAIL"] and request.url.params["matchId"] == "game-3"
            data = {"id": "game-3", "score": ["game-3", 3], "matchHalfAdsEndTime": 12345}
        else:
            assert request.url.path == probe["CATALOG"]
            payload = json.loads(request.content)
            assert payload["matchId"] == "game-3" and payload["displayPage"] == "MATCH"
            posts.append(payload["displayPlatform"])
            data = {"matchId": "game-3", "displayPage": "MATCH", "adPagePositionData": {"slot": ["ad"]}}
        return httpx.Response(200, json={"status": 200, "data": data})

    observe = probe["observe"]
    monkeypatch.setitem(
        observe.__globals__, "_client", lambda timeout: httpx.Client(transport=httpx.MockTransport(handler))
    )
    result = observe("game-3", "")
    assert posts == ["PC", "H5"] and result["samples"][0]["both_catalogs_populated"]
    assert result["event_acceptance"] == "BLOCKED"


def test_initial_live_phase_uses_detail_and_counts_only_same_match_streams(script, monkeypatch):
    probe = script("test5_match")
    observe = probe["observe"]

    def handler(request):
        assert request.url.host == "api.example.test"
        if request.url.path == probe["HOME"]:
            data = {"living_group": [{"match": [
                {"id": "game-1", "status_id": 1}, {"id": "game-2", "status_id": 2},
                {"id": "game-3", "status_id": 3, "is_blocked": True},
            ]}]}
        elif request.method == "GET":
            assert request.url.params["matchId"] == "game-2"
            if request.url.path == probe["DETAIL"]:
                data = {"id": "game-2", "score": ["game-2", 3]}
            elif request.url.path == probe["ANCHORS"]:
                return httpx.Response(200, json={"code": 0, "success": True, "detail": {
                    "anchorIds": [23, "23"], "streams": [{"matchId": "game-2", "link": "private-stream"}],
                }})
            else:
                assert request.url.path == probe["STREAMS"]
                data = [{"matchId": "game-2", "url": "https://example.invalid/private-stream"}]
        else:
            assert request.url.path == probe["CATALOG"] and json.loads(request.content)["matchId"] == "game-2"
            data = {"matchId": "game-2", "displayPage": "MATCH", "adPagePositionData": {}}
        return httpx.Response(200, json={"status": 200, "data": data})

    monkeypatch.setitem(
        observe.__globals__, "_client", lambda timeout: httpx.Client(transport=httpx.MockTransport(handler))
    )
    result = observe("", "", streams=True, playing=True)
    sample, = result["samples"]
    assert sample["halftime"] and sample["stream_entries"] == 1
    assert sample["anchor_count"] == 1 and sample["anchor_stream_entries"] == 1
    assert result["event_acceptance"] == "BLOCKED" and "private-stream" not in json.dumps(result)
    assert probe["_stream_count"]([], "game-2") == 0
    for malformed in (None, {}, [None], [{}], [{"match_id": "game-9"}]):
        with pytest.raises(Unavailable):
            probe["_stream_count"](malformed, "game-2")
    read = probe["_anchor_counts"]
    good = {"code": 0, "success": True, "detail": {"streams": [], "anchorIds": []}}
    assert read(httpx.Response(200, json=good), 1024, "game-2") == {"anchor_count": 0, "anchor_stream_entries": 0}
    for bad in (
        {**good, "code": False}, {**good, "success": False}, {**good, "status": 403},
        {"code": 0, "success": True, "data": good["detail"]},
        {**good, "detail": {"streams": []}}, {**good, "detail": {**good["detail"], "matchId": "game-9"}},
    ):
        with pytest.raises(Unavailable):
            read(httpx.Response(200, json=bad), 1024, "game-2")
