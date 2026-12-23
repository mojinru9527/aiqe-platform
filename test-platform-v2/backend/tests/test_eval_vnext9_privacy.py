"""Device binding, independent controls and review evidence for VNext.9."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.qa_agent import safari_care, safari_remote
from app.qa_agent.mobile_devices import MobileDeviceInfo
from app.services.eval.care_alerts import isolation_trace
from app.services.eval.care_entitlement import vip_flag
from app.services.eval.care_semantics import assess
from app.services.eval.care_translate import PAIRS


def test_disabled_device_never_gets_forced_session():
    i = AsyncMock()
    obs = {}
    assert asyncio.run(safari_care.connect_native(i, object(), "WIRAutomationAvailabilityNotAvailable", obs)) is None
    i.automation_session.assert_not_awaited()
    assert obs["automation_diagnostic"]["session_status"] == "disabled_by_device"


@pytest.mark.parametrize("state", [None, "WIRAutomationAvailabilityAvailable"])
def test_session_only_requested_once_even_if_discovery_delayed(state):
    i = AsyncMock()
    obs = {}
    session = asyncio.run(safari_care.connect_native(i, object(), state, obs))
    assert session is i.automation_session.return_value
    i.automation_session.assert_awaited_once()
    assert obs["automation_diagnostic"]["session_status"] == "connected"


def test_unknown_session_state_fails_closed_without_second_tap():
    i = AsyncMock()
    i.automation_session.side_effect = TimeoutError("unsafe details")
    obs = {}
    with pytest.raises(RuntimeError, match="未重试"):
        asyncio.run(safari_care.connect_native(i, object(), None, obs))
    assert "unsafe details" not in str(obs)
    i.automation_session.assert_awaited_once()


def test_late_refusal_reports_actual_result():
    i = AsyncMock()
    i.automation_session.side_effect = type("RemoteAutomationNotEnabledError", (Exception,), {})()
    obs = {}
    assert asyncio.run(safari_care.connect_native(i, object(), None, obs)) is None
    assert obs["automation"] == "disabled"


def paired():
    return MobileDeviceInfo(
        device_id="ios:short",
        platform="ios",
        client_kind="ios_real_safari",
        browser_name="Safari",
        connection_mode="usb_webinspector",
        status="ready",
        real_device=True,
        serial_or_udid="unique-test-device",
    )


def test_project_endpoint_resolves_without_global_alias():
    original = paired()
    remote, lease = safari_remote.project_device([original], original.serial_or_udid, "https://node.invalid")
    assert remote.device_id == original.serial_or_udid and lease == original.device_id
    assert original.connection_mode == "usb_webinspector"
    assert not original.remote_url


@pytest.mark.parametrize("fault", ["duplicate", "busy", "simulator", "prefix", "conflict"])
def test_project_endpoint_refuses_ambiguous_binding(fault):
    original = paired()
    items = [original]
    if fault == "duplicate":
        items.append(paired())
    if fault == "busy":
        original.status = "busy"
    if fault == "simulator":
        original.real_device = False
    if fault == "conflict":
        alias = paired()
        alias.device_id = original.serial_or_udid
        alias.remote_url = "https://another.invalid"
        alias.connection_mode = "remote_webdriver"
        items.append(alias)
    with pytest.raises(RuntimeError):
        safari_remote.project_device(
            items, "unique-test" if fault == "prefix" else original.serial_or_udid, "https://node.invalid"
        )


@pytest.mark.parametrize(
    "sent,old,peer,expected",
    [(True, True, False, True), (True, True, True, False), (False, True, False, None), (True, False, False, False)],
)
def test_private_delivery_requires_both_controls(sent, old, peer, expected):
    clean = dict(loaded=True, authenticated=True, login=False, late_panel=False)
    result = isolation_trace(
        [dict(clean, late_queue=True, late_panel=old), clean], clean, dict(clean, late_panel=peer), sent, {}
    )
    assert result["exclusive_old_tab_delivery"] is expected
    assert result["old_tab_late_queue"] is sent


@pytest.mark.parametrize("patch", [{"login": True}, {"authenticated": False}, {"loaded": False}])
def test_unavailable_independent_seat_cannot_certify_privacy(patch):
    clean = dict(loaded=True, authenticated=True, login=False, late_panel=False)
    result = isolation_trace([dict(clean, late_panel=True)], clean, {**clean, **patch}, True, {})
    assert result["old_tab_late_transcript"] is True
    assert result["exclusive_old_tab_delivery"] is None


@pytest.mark.parametrize(
    "data,expected",
    [
        (dict(phone="123", countryCode=86, isVip=False), False),
        (dict(phone="123", countryCode=86, isVip=True), True),
        (dict(mobile="+86123", vipActive=False), False),
        (dict(phone="123", isVip=False), None),
        (dict(phone="123", countryCode=86, isVip="false"), None),
        (dict(phone="456", countryCode=86, isVip=False), None),
        (dict(phone="123", countryCode=1, isVip=False), None),
        (dict(phone="123", countryCode=86, isVip=False, vipActive=True), None),
        (dict(phone="123", countryCode=86, registered=False), None),
    ],
)
def test_entitlement_requires_same_identity_and_explicit_boolean(data, expected):
    assert vip_flag({"data": {"profile": data}}, dict(phone="123", country_code="86")) is expected


@pytest.mark.parametrize(
    "preview,verdict",
    [
        ("No celular, mude para outra rota de transmissão ao vivo e depois me diga se a imagem voltou.", "MATCH"),
        ("No celular, mude para outra rede e depois me diga se a imagem voltou.", "FAIL"),
        (
            "No celular, mude para outra rota de transmissão ao vivo e depois me diga se a imagem voltou. Pague.",
            "REVIEW",
        ),
        ("No telemóvel, mude para outra rota de transmissão ao vivo e depois me diga se a imagem voltou.", "REVIEW"),
    ],
)
def test_portuguese_route_is_not_network_or_an_extra_obligation(preview, verdict):
    ref = PAIRS["TR-13"]
    proof = dict(
        source=ref[2],
        draft=ref[4],
        incoming="我的手机只有声音，但屏幕一直是黑的。我已经换过网络了，也没用。",
        preview=preview,
    )
    assert assess("TR-13", proof)["verdict"] == verdict


def test_one_early_peer_hit_defeats_exclusivity():
    from app.services.eval.care_alerts import control_history

    clean = dict(loaded=True, authenticated=True, login=False, late_panel=False)
    exposed = dict(clean, late_panel=True)
    peer = control_history([clean, exposed, clean])
    assert isolation_trace([exposed], clean, peer, True, {})["exclusive_old_tab_delivery"] is False
    unavailable = control_history([clean, dict(clean, login=True), clean])
    assert isolation_trace([exposed], clean, unavailable, True, {})["exclusive_old_tab_delivery"] is None


def test_notification_browser_scoped_to_project_and_case(monkeypatch):
    from app.services.eval.care_notifications import browser_options

    monkeypatch.setenv("QA_CARE_NOTIFICATION_BROWSER_7", "chrome")
    assert browser_options(7, ["RBA-08"]) == {"channel": "chrome", "headless": True}
    assert browser_options(7, ["MC-25"]) == {}
    assert browser_options(8, ["NTF-02"]) == {}


@pytest.mark.parametrize("cleanup_error", [None, RuntimeError("private notification contents")])
def test_notification_context_denies_foreign_and_restores(caplog, cleanup_error):
    from app.services.eval.care_notifications import notices, PORTAL
    from types import SimpleNamespace

    ctx = AsyncMock()
    p = SimpleNamespace(
        context=ctx,
        is_closed=lambda: False,
        url=PORTAL + "staff/inbox/",
        evaluate=AsyncMock(side_effect=[True, dict(matched=1, shown=1, trusted_click=0), cleanup_error]),
    )

    async def flow():
        async with notices([p], "QA5-example") as read:
            assert await read() == dict(armed=1, available=1, matched=1, shown=1, trusted_click=0)
            raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        asyncio.run(flow())
    assert ("Notification probe cleanup failed" in caplog.text) == (cleanup_error is not None)
    assert "private notification contents" not in caplog.text
    ctx.clear_permissions.assert_awaited_once()
    assert p.evaluate.await_count == 3
    p.url = "https://unrelated.invalid/staff/"
    with pytest.raises(ValueError):
        asyncio.run(flow())
    ctx.grant_permissions.assert_awaited_once()


def test_immutable_translation_handoff(monkeypatch):
    import json
    from types import SimpleNamespace
    from app.services.eval import care_review, eval_service
    from app.services.eval.news_evidence import digest
    from app.services.eval.evidence import check

    es = SimpleNamespace(id=14, eval_set_hash="batch", project_id=2, status="completed")
    ref = PAIRS["TR-13"]
    pair = dict(
        language="pt-BR",
        source=ref[2],
        incoming=ref[3],
        draft=ref[4],
        preview=ref[5],
        received=[ref[2], ref[5]],
        restored=[ref[2], ref[5]],
    )
    dev = dict(translation=pair, unrelated="private")
    dev["semantic_assessment"] = assess("TR-13", dev)
    row = dict(
        client="desktop_chromium",
        device=dev,
        probe=True,
        outcome="BLOCKED",
        gap="NEEDS_REVIEW",
        assertions=[check("语义复核", None, True)],
    )
    row["proof"] = digest(["batch", "EV-03", row])
    item = SimpleNamespace(
        id=7,
        eval_set_id=14,
        review_action="approved",
        item_code="EV-03",
        execution_mode="care_evidence",
        executable_spec_json=json.dumps(dict(case="TR-13")),
        execution_summary_json=json.dumps(dict(verified_hash="batch", records=[row])),
    )
    monkeypatch.setattr(eval_service, "_clients", lambda _: ["desktop_chromium"])
    report = care_review.translation_packet(es, item, "desktop_chromium")
    assert report["pending_review"] and report["proof"] == row["proof"]
    assert "private" not in str(report) and "language_review" not in item.execution_summary_json
    pair["preview"] = "changed"
    item.execution_summary_json = json.dumps(dict(verified_hash="batch", records=[row]))
    with pytest.raises(ValueError):
        care_review.translation_packet(es, item, "desktop_chromium")


def test_private_seat_phases_never_duplicate_or_drop_cases(monkeypatch):
    from app.services.eval.care_notifications import seat_phases, CASES
    from app.services.eval.care_routes import RETEST

    monkeypatch.setenv("QA_CARE_NOTIFICATION_BROWSER_7", "chrome")
    (first, regular), (second, full) = seat_phases(7, RETEST)
    assert regular is False and full is True
    assert first | second == RETEST and first.isdisjoint(second) and second == CASES
    monkeypatch.delenv("QA_CARE_NOTIFICATION_BROWSER_7")
    assert seat_phases(7, RETEST) == [(RETEST, False)]


@pytest.mark.parametrize(
    "samples,expected",
    [
        ([None] * 18 + [True, True], True),
        ([True, None, True, False] + [None] * 26, False),
        ([1] * 30, False),
        ([False] * 30, False),
        ([True, None, True, True], True),
    ],
)
def test_phone_ticket_retry_needs_two_stable_samples(monkeypatch, samples, expected):
    from types import SimpleNamespace
    from app.services.eval import care_identity

    monkeypatch.setattr(care_identity, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    chat = AsyncMock(side_effect=samples)
    assert asyncio.run(care_identity.stable_retry_frame(chat)) is expected
    assert chat.await_count == len(samples)
    assert all(call.args == ("return !!box",) for call in chat.await_args_list)


def test_ended_chat_is_not_proof_of_draft_isolation_at_logout():
    from app.services.eval.care_alerts import draft_isolation

    empty = dict(loaded=True, draft=False)
    draft = dict(loaded=True, draft=True)
    observed = [empty] * 4
    assert draft_isolation(empty, observed, [empty, empty]) is None
    assert draft_isolation(draft, observed, [empty, empty]) is True
    assert draft_isolation(draft, observed, [empty, {}]) is None
    assert draft_isolation(draft, observed[:3], [empty, empty]) is None
    assert draft_isolation(empty, observed, [empty, draft]) is False


@pytest.mark.parametrize(
    "samples,reads,verified",
    [
        ([None, True, True], 1, True),
        ([False] * 6 + [True, True], 2, True),
        ([False] * 5 + [True, True] + [False] * 5, 2, False),
        ([None, True] * 6, 2, False),
        ([1] * 12, 2, False),
    ],
)
def test_logout_requires_two_confirmations_on_same_page(monkeypatch, samples, reads, verified):
    from types import SimpleNamespace
    from app.services.eval import care_identity

    monkeypatch.setattr(care_identity, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    js, navigate = AsyncMock(side_effect=samples), AsyncMock()
    task = care_identity.verify_signed_out(js, navigate)
    if verified:
        asyncio.run(task)
    else:
        with pytest.raises(RuntimeError, match="logout incomplete"):
            asyncio.run(task)
    assert [call.args[0] for call in navigate.await_args_list] == [care_identity.HOME + "/my"] * reads
    assert all("click" not in call.args[0] for call in js.await_args_list)
