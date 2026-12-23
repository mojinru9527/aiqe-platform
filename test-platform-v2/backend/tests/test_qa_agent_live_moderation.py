from __future__ import annotations

import json
from dataclasses import asdict
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest

from app.qa_agent.live_moderation import (
    SpeechBlocked, WebChatMarker, speak_after_mute_check, temporary_test_recall,
)

ADMIN = "https://admin.example.test"
ROW = {"id": 712, "userId": "61"}


def speaker():
    headers = {"uid": "61", "accessToken": "sample", "Device": "WEB", "node": "camel"}
    return SimpleNamespace(uid="61", headers=headers, guard=lambda: None)


@pytest.mark.parametrize("device,node", [("ANDROID", "app"), ("IOS", "camel"), ("WEB", "app"), ("", "")])
def test_native_or_unknown_identity_cannot_modify_web_mutes(device, node):
    user = speaker()
    user.headers.update(Device=device, node=node)
    events = []
    with client_for([], events) as c, pytest.raises(SpeechBlocked):
        speak_after_mute_check(c, user, lambda _: pytest.fail("sent"), allow_removal=True)
    assert events == []


def page(*rows):
    return {"status": 200, "data": {"total": len(rows), "records": list(rows)}}


def client_for(answers, events, origin=ADMIN):
    def handle(request):
        kind = request.url.path.split("/")[-1]
        assert request.method == "POST" and request.url.path == f"/ee/account/ForbiddenUsers/{kind}"
        args = parse_qs(request.content.decode())
        assert set(args) == ({"userId", "current", "size"} if kind == "query" else {"id"})
        assert "accesstoken" not in request.headers
        events.append((kind, args.get("userId", args.get("id"))[0]))
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    return httpx.Client(base_url=origin, transport=httpx.MockTransport(handle), follow_redirects=True)


def test_check_every_send_and_delete_only_exact_record_ids():
    second = {"id": "892", "userId": 61}
    ok = {"status": 200}
    answers = [page(), page(ROW, second), page(second, ROW), ok, page(second), ok, page()]
    events = []
    user = speaker()
    with client_for(answers, events) as c:
        def send(who):
            assert who is user
            events.append(("send", who.uid))
            return "sent"

        clear, _ = speak_after_mute_check(c, user, send)
        result, reply = speak_after_mute_check(c, user, send, allow_removal=True)
    assert not answers and reply == "sent"
    assert clear.matched == clear.removed == 0 and len(clear.readbacks) == 1
    assert result.matched == result.removed == 2 and len(result.readbacks) == 4
    assert all(len(digest) == 64 for digest in result.readbacks)
    check = ("query", "61")
    assert events == [check, ("send", "61"), check, check, ("del", "712"), check, ("del", "892"),
                      check, ("send", "61")]


@pytest.mark.parametrize("answer", [
    page(ROW, {"id": 5, "userId": 68}), page(ROW, ROW), page({"id": False, "userId": 61}),
    page({"id": 11}), page({"id": "712", "userId": "061"}), page({"id": "../", "userId": 61}),
    {"status": 200, "data": {"total": 1, "records": []}},
    {"status": 200, "data": {"total": False, "records": []}},
    {"status": 200, "data": {"total": 0}}, {**page(), "success": False}, {**page(), "code": 403},
    httpx.Response(200, text="<html>Login</html>"), httpx.Response(302, headers={"location": "/login"}),
    httpx.Response(401, json=page()), httpx.ReadTimeout("unavailable"),
])
def test_bad_or_incomplete_query_never_removes_or_sends(answer):
    events = []
    with client_for([answer], events) as c, pytest.raises(SpeechBlocked):
        speak_after_mute_check(c, speaker(), lambda _: pytest.fail("sent"), allow_removal=True)
    assert events == [("query", "61")]


@pytest.mark.parametrize("answers,expected_deletes", [
    ([page(ROW), page()], 0),
    ([page(ROW), page({"id": 712, "userId": "61", "revision": 2})], 0),
    ([page(ROW), page(ROW), {"status": 200, "data": False}], 1),
    ([page(ROW), page(ROW), {"status": 403}], 1),
    ([page(ROW), page(ROW), {"status": 200}, page(ROW)], 1),
    ([page(ROW), page(ROW), {"status": 200}, httpx.ReadTimeout("lost")], 1),
])
def test_changed_rows_and_unverified_removal_block_speech(answers, expected_deletes):
    events = []
    with client_for(answers, events) as c, pytest.raises(SpeechBlocked):
        speak_after_mute_check(c, speaker(), lambda _: pytest.fail("sent"), allow_removal=True)
    assert events.count(("del", "712")) == expected_deletes


def test_origin_authorization_identity_and_fence_are_checked():
    events = []
    user = speaker()

    def fail(_):
        pytest.fail("sent")

    with client_for([], events, "https://admin.invalid") as c, pytest.raises(SpeechBlocked):
        speak_after_mute_check(c, user, fail, allow_removal=True)
    with client_for([page(ROW), page()], events) as c:
        with pytest.raises(SpeechBlocked):
            speak_after_mute_check(c, user, fail)
        user.headers["uid"] = "62"
        with pytest.raises(SpeechBlocked):
            speak_after_mute_check(c, user, fail, allow_removal=True)
        user.headers["uid"] = "61"

        def check_lease():
            if len(events) >= 2:
                raise PermissionError("expired")

        user.guard = check_lease
        with pytest.raises(PermissionError):
            speak_after_mute_check(c, user, fail, allow_removal=True)
    assert events == [("query", "61"), ("query", "61")]


@pytest.mark.parametrize("problem", ["none", "timeout", "viewer", "replace", "collision", "partial", "delete_timeout"])
def test_temporary_web_rule_is_owned_checked_and_removed(problem, monkeypatch):
    monkeypatch.setattr("app.qa_agent.live_moderation.time.sleep", lambda _: None)
    marker = WebChatMarker()
    rows = [{"id": 91, "content": marker.text}] if problem == "collision" else []
    events, snapshots = [], []

    def handle(request):
        operation = request.url.path.rsplit("/", 1)[-1]
        assert request.method == "POST" and request.url.path == f"/ee/account/ForbidSensitiveWords/{operation}"
        assert "accesstoken" not in request.headers
        events.append(operation)
        result = {"status": 200, "data": True}
        if operation == "query":
            assert parse_qs(request.content.decode()) == {"content": [marker.text], "current": ["1"], "size": ["100"]}
            result = page(*rows)
            if problem == "partial":
                result["data"]["total"] = 2
        elif operation == "add":
            assert not rows and json.loads(request.content) == {"content": marker.text}
            rows.append({"id": 91, "content": marker.text})
            if problem == "timeout":
                raise httpx.ReadTimeout("add committed but acknowledgement missing")
        else:
            assert operation == "del" and parse_qs(request.content.decode()) == {"id": ["91"]}
            assert rows and rows.pop()["id"] == 91
            if problem == "delete_timeout":
                raise httpx.ReadTimeout("delete committed but acknowledgement missing")
        return httpx.Response(200, json=result)

    def run():
        with httpx.Client(base_url=ADMIN, transport=httpx.MockTransport(handle)) as client:
            with temporary_test_recall(client, marker, checkpoint=lambda r: snapshots.append(asdict(r))) as event:
                assert event.row_id == "91" and event.command_ms <= event.confirmed_ms
                assert not event.removed
                if problem == "viewer":
                    raise TimeoutError("lost observer")
                if problem == "replace":
                    rows[0]["id"] = 92

    if problem in {"none", "delete_timeout"}:
        run()
    else:
        with pytest.raises(TimeoutError if problem == "viewer" else SpeechBlocked):
            run()
    if problem in {"collision", "partial"}:
        assert events == ["query"] and not snapshots
    elif problem == "replace":
        assert "del" not in events and not snapshots[-1]["removed"]
    else:
        assert events.count("add") == events.count("del") == 1 and not rows
        assert snapshots[-1]["removed"] and events[-1] == "query"
        assert all(len(digest) == 64 for digest in snapshots[-1]["digests"])


def test_web_rule_does_not_take_operator_supplied_words():
    with pytest.raises(TypeError):
        WebChatMarker(text="ordinary message")
    with client_for([], [], "https://admin.invalid") as c, pytest.raises(SpeechBlocked):
        with temporary_test_recall(c, WebChatMarker(), checkpoint=lambda _: None):
            pytest.fail("untrusted origin accepted")
