"""VNext.10. Close remaining P0/P1 Testing Agent evidence and driver capability gaps fail-closed."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.qa_agent import care_tabs, iphone_mcp, safari_fault
from app.services.eval import (
    care_access,
    care_alerts,
    care_blockers,
    care_contract,
    care_events,
    care_keyboard,
    care_members,
    care_notifications,
    care_presence,
    care_readouts,
    care_review,
    care_switch_phone,
    care_translate,
    news_evidence,
)
from app.services.eval.change_sources import digest
from app.services.eval.planning import CHANNELS


# ---------------------------------------------------------------------------
# 1. P0 · RBA-08 & NTF-02: phase-tagged notices, channel separation, in-flight draft
# ---------------------------------------------------------------------------


def test_notice_channel_never_equates_dom_toast_to_system_notification():
    dom_only = care_notifications.classify_notice_channel(
        {"matched": 0, "shown": 0, "trusted_click": 0},
        dom_toast_clicked=True,
    )
    assert dom_only["channel"] == "dom_toast"
    assert dom_only["dom_toast_clicked"] is True
    assert dom_only["system_notification_verified"] is False

    unclicked_browser = care_notifications.classify_notice_channel(
        {"matched": 1, "shown": 1, "trusted_click": 0},
        dom_toast_clicked=True,
    )
    assert unclicked_browser["channel"] == "browser_notification_unclicked"
    assert unclicked_browser["system_notification_verified"] is False

    verified_os = care_notifications.classify_notice_channel(
        {"matched": 1, "shown": 1, "trusted_click": 1},
        dom_toast_clicked=False,
    )
    assert verified_os["channel"] == "system_notification"
    assert verified_os["system_notification_verified"] is True


def test_in_flight_draft_trace_separates_end_clear_from_logout_leak():
    active = {"draft": True, "panel": True, "loaded": True}
    cleared_by_end = {"draft": False, "panel": True, "loaded": True}
    clean_samples = [{"draft": False, "loaded": True}] * 4
    clean_switched = [{"draft": False, "loaded": True}] * 2

    trace_cleared = care_alerts.in_flight_draft_trace(active, cleared_by_end, clean_samples, clean_switched)
    assert trace_cleared["active_draft_bound"] is True
    assert trace_cleared["cleared_by_end"] is True
    assert trace_cleared["present_at_logout"] is False
    assert trace_cleared["observed_across_logout"] is False
    assert care_alerts.draft_isolation(cleared_by_end, clean_samples, clean_switched) is None

    trace_observed = care_alerts.in_flight_draft_trace(active, active, clean_samples, clean_switched)
    assert trace_observed["present_at_logout"] is True
    assert trace_observed["observed_across_logout"] is True
    assert care_alerts.draft_isolation(active, clean_samples, clean_switched) is True

    leaked_switched = [{"draft": False, "loaded": True}, {"draft": True, "loaded": True}]
    trace_leaked = care_alerts.in_flight_draft_trace(active, cleared_by_end, clean_samples, leaked_switched)
    assert trace_leaked["switch_leak_samples"] == [1]
    assert care_alerts.draft_isolation(cleared_by_end, clean_samples, leaked_switched) is False


def test_stale_notice_audit_tracks_transfer_and_switch_independently():
    audit = care_presence.stale_notice_audit(
        {"still_owner": True, "selected": False, "denied": True, "blocked": True, "hidden": True},
        switch_check={"reauthenticated": True, "blocked": True, "hidden": True},
        notification_channel=care_notifications.classify_notice_channel(
            {"matched": 1, "shown": 1, "trusted_click": 0}, dom_toast_clicked=True
        ),
    )
    assert audit["transfer_permission_revoked"] is True
    assert audit["switch_permission_revoked"] is True
    assert audit["dom_toast_clicked"] is True
    assert audit["system_notification_verified"] is False


# ---------------------------------------------------------------------------
# 2. P0 · HOST-03, MC-08, INB-07: avatar, summary/draft diff, unread control, clean identity, iOS stale tab
# ---------------------------------------------------------------------------


def test_summary_draft_diff_and_avatar_visibility_audit():
    before = {
        "old": 0,
        "draft": 0,
        "avatars": ["https://cdn.example.test/b.png"],
        "avatar_probe": {"total": 1, "visible": 1, "loaded": 1},
    }
    after = {
        "old": 0,
        "draft": 0,
        "avatars": ["https://cdn.example.test/b.png"],
        "avatar_probe": {"total": 1, "visible": 1, "loaded": 1},
    }
    diff = care_switch_phone.summary_draft_diff(before, after)
    assert diff["clean"] is True and diff["leaked_draft_delta"] == 0

    audit = care_switch_phone.avatar_visibility_audit(["https://cdn.example.test/a.png"], before, after)
    assert audit["counts"] == [1, 1, 1]
    assert audit["visible_loaded_stable"] is True
    assert audit["distinct_from_owner"] is True

    same_avatar = care_switch_phone.avatar_visibility_audit(["https://cdn.example.test/b.png"], before, after)
    assert same_avatar["distinct_from_owner"] is False


def test_unread_control_summary_never_fabricates_zero():
    missing = care_readouts.unread_control_summary([None, None], {"scrolled": True})
    assert missing["pair"] is None and missing["positive_control_verified"] is False

    positive = care_readouts.unread_control_summary([2, 2], {"scrolled": True, "positive_control": True})
    assert positive["pair"] == [2, 2]
    assert positive["positive_control_verified"] is True
    assert positive["delta"] == 0


def test_clean_mobile_account_resolves_distinct_identity(tmp_path, monkeypatch):
    members_file = tmp_path / "members.json"
    members_file.write_text(
        json.dumps(
            {
                "environment": "test5",
                "origin": care_members.HOME,
                "accounts": {
                    "pc": {"phone": "10001", "password": "p1", "country_code": "1"},
                    "h5": {"phone": "10002", "password": "p2", "country_code": "1"},
                    "clean_h5": {"phone": "10003", "password": "p3", "country_code": "1"},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("QA_CARE_MEMBERS_7", str(members_file))
    pair = care_members.fixtures(7)
    clean = care_members.clean_mobile_account(7, pair)
    assert clean is not None and clean["phone"] == "10003"


def test_safari_tab_verifies_independent_handle_and_four_tuple_stale_read():
    handles = ["tab-origin"]
    current = ["tab-origin"]

    class FakeSwitch:
        async def new_window(self, kind):
            assert kind == "tab"
            handles.append("tab-stale")
            current[0] = "tab-stale"

        async def window(self, h):
            current[0] = h

    class FakeDriver:
        def __init__(self):
            self.switch_to = FakeSwitch()
            self.closed = []

        async def get_current_window_handle(self):
            return current[0]

        async def get_window_handles(self):
            return list(handles)

        async def get(self, url):
            assert url == care_tabs.ENTRY

        async def close(self):
            self.closed.append(current[0])
            handles.remove(current[0])

    driver = FakeDriver()
    frame = AsyncMock(side_effect=[True, [1, 0, 0, 0]])
    tap = AsyncMock()

    async def run():
        async with care_tabs.safari_tab(driver, tap, frame, "QA5-tag") as read:
            assert current[0] == "tab-origin"
            result = await read("probe")
            assert result == [1, 0, 0, 0]
            assert current[0] == "tab-origin"

    asyncio.run(run())
    assert driver.closed == ["tab-stale"]


# ---------------------------------------------------------------------------
# 3. P0 · MC-15 iOS: page-scoped offline fault & strict anti-substitution gate
# ---------------------------------------------------------------------------


def test_safari_isolated_offline_fault_arms_and_restores_without_os_change():
    eval_calls = []
    frame_calls = []

    async def fake_eval(script):
        eval_calls.append(script)
        return True

    async def fake_frame(script):
        frame_calls.append(script)
        if "__qaFrameOffline" in script and "?.()" in script:
            return {"restored": True, "blocked_fetch": 1, "blocked_ws": 1}
        return True

    safari_fault.attach_isolated(fake_eval, support_frame=fake_frame)
    assert fake_eval.fault_modes == {"ticket", "offline"}
    assert fake_eval.offline_mechanism == "safari_frame_offline"

    async def run():
        async with fake_eval.care_fault("offline") as hits:
            assert hits() == 0
        assert hits() == 2

    asyncio.run(run())
    assert len(eval_calls) == 2 and len(frame_calls) == 2


def test_mc15_rejects_ticket_substitution_or_device_network_modification():
    checks = care_contract.MATRIX["MC-15"].split()
    observations = dict(zip(checks, [care_events.present([1]), care_events.same([1, 1], [1, 1])], strict=True))
    binding = {"client": "ios_real_safari"}
    base = {
        "binding": binding,
        "observations": observations,
        "observation_binding": digest([binding, observations]),
        "page_offline_supported": True,
        "offline_verified": True,
        "restored_online": True,
        "offline_mechanism": "safari_frame_offline",
        "device_network_modified": False,
        "ticket_fault_substituted": False,
    }
    assert care_events.checked("MC-15", base, checks) is True
    assert care_events.checked("MC-15", {**base, "offline_mechanism": "ticket"}, checks) is False
    assert care_events.checked("MC-15", {**base, "device_network_modified": True}, checks) is False
    assert care_events.checked("MC-15", {**base, "ticket_fault_substituted": True}, checks) is False


# ---------------------------------------------------------------------------
# 4. P0 · SEAT-15 & INB-07 Web: entry diagnostics & batch scope integrity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "diag,expected",
    [
        ({"iframe_has_composer": True}, "ready"),
        (
            {
                "iframe_has_composer": False,
                "config_http_status": 503,
                "ready_state": "complete",
                "url_matches_entry": True,
            },
            "service_unavailable",
        ),
        (
            {"iframe_has_composer": False, "ready_state": "loading", "url_matches_entry": True},
            "page_not_ready",
        ),
        (
            {
                "iframe_has_composer": False,
                "ready_state": "complete",
                "url_matches_entry": True,
                "support_iframe_count": 1,
            },
            "iframe_not_ready",
        ),
        (
            {
                "iframe_has_composer": False,
                "ready_state": "complete",
                "url_matches_entry": True,
                "support_iframe_count": 0,
                "entry_button_count": 0,
                "config_enabled": True,
            },
            "recognition_failed",
        ),
        (
            {
                "iframe_has_composer": False,
                "ready_state": "complete",
                "url_matches_entry": True,
                "support_iframe_count": 0,
                "entry_button_count": 0,
                "config_enabled": False,
            },
            "service_unavailable",
        ),
    ],
)
def test_classify_entry_failure_distinguishes_causes(diag, expected):
    assert care_members.classify_entry_failure(diag) == expected


def test_batch_receipt_scope_blocks_single_rerun_override():
    full = care_contract.verify_batch_receipt_scope("h1", "h1", ["SEAT-15", "INB-07"], ["SEAT-15", "INB-07"])
    assert full["valid"] is True

    single_rerun = care_contract.verify_batch_receipt_scope("h1", "h1", ["SEAT-15", "INB-07"], ["SEAT-15"])
    assert single_rerun["valid"] is False
    assert single_rerun["reason"] == "partial_rerun_cannot_override_batch"
    assert single_rerun["missing_cases"] == ["INB-07"]

    wrong_batch = care_contract.verify_batch_receipt_scope("h1", "h2", ["SEAT-15"], ["SEAT-15"])
    assert wrong_batch["valid"] is False
    assert wrong_batch["reason"] == "batch_hash_mismatch"


# ---------------------------------------------------------------------------
# 5. P0 · TR-13 & TR-25: sent target language correspondence & 3-client review separation
# ---------------------------------------------------------------------------


def test_tr13_request_target_language_and_correspondence():
    sent = care_translate.request_target_language({"targetLanguage": "pt-BR", "text": "hello"})
    assert sent == {"code": "pt-BR", "label": "巴西葡萄牙语"}

    code, _, src, _, draft, _, _ = care_translate.PAIRS["TR-13"]
    preview = "Por favor, troque o sinal da transmissão no celular."
    corr = care_translate.translation_correspondence(
        code=code,
        expected_label="巴西葡萄牙语",
        sent_target=sent,
        response_targets=[],
        visible_targets=[],
        source=src,
        incoming="手机看直播卡顿，换了网络还是不行",
        draft=draft,
        preview=preview,
        received=[src, preview],
    )
    assert corr["target_language_confirmed"] is True
    assert corr["received_exact_pair"] is True
    assert corr["internal_zh_leaked"] is False
    assert corr["complete"] is True

    leaked = care_translate.translation_correspondence(
        code=code,
        expected_label="巴西葡萄牙语",
        sent_target=sent,
        response_targets=[],
        visible_targets=[],
        source=src,
        incoming="手机看直播卡顿",
        draft=draft,
        preview=preview,
        received=[src, "手机看直播卡顿", preview],
    )
    assert leaked["internal_zh_leaked"] is True
    assert leaked["complete"] is False


def test_tr25_review_bundle_enforces_three_client_separation(monkeypatch):
    es = SimpleNamespace(project_id=1, id=10, eval_set_hash="batch-10")
    item = SimpleNamespace(id=20)
    monkeypatch.setattr("app.services.eval.eval_service._clients", lambda _item: list(CHANNELS[1:]))

    def distinct_pkt(_es, _item, client):
        return {
            "client": client,
            "proof": f"proof-{client}",
            "evidence_sha256": f"sha-{client}",
            "bilingual_adjudication_required": True,
        }

    monkeypatch.setattr(care_review, "translation_packet", distinct_pkt)
    bundle = care_review.translation_review_bundle(es, item)
    assert bundle["separated_by_client"] is True
    assert bundle["bilingual_adjudication_required"] is True
    assert list(bundle["packets"]) == list(CHANNELS[1:])

    def colliding_pkt(_es, _item, client):
        return {"client": client, "proof": "same-proof", "evidence_sha256": f"sha-{client}"}

    monkeypatch.setattr(care_review, "translation_packet", colliding_pkt)
    with pytest.raises(ValueError, match="三端复核包未隔离"):
        care_review.translation_review_bundle(es, item)


# ---------------------------------------------------------------------------
# 6. P1 · NEXT-05: native IME / app background separation & iPhone MCP WDA lifecycle
# ---------------------------------------------------------------------------


def test_next05_never_equates_safari_tab_restore_to_app_background(monkeypatch):
    monkeypatch.setattr(care_keyboard, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    lab = SimpleNamespace(record=Mock())
    evaluate = AsyncMock(side_effect=[dict(x=0, y=0, h=700), dict(offset=0, h=420)])
    evaluate.tap_field = AsyncMock()
    evaluate.test_composition = None
    evaluate.native_ime_probe = None
    evaluate.test_rotation = None
    evaluate.app_background_cycle = None
    evaluate.background_cycle = AsyncMock(return_value=True)
    chat = AsyncMock(
        side_effect=[
            dict(x=3, y=4, n=1),
            [330, 370, True],
            True,
            True,
            True,
            [True, True, 1],
        ]
    )
    asyncio.run(care_keyboard.keyboard(lab, "ios_real_safari", {}, evaluate, chat))
    kwargs = lab.record.call_args.kwargs
    assert kwargs["details"]["tab_restored"] is True
    assert kwargs["details"]["app_background_verified"] is False
    assert kwargs["后台恢复"] is None

    diag = care_blockers.diagnose(
        "NEXT-05",
        {"outcome": "BLOCKED", "gap": "CAPABILITY_GAP", "device": kwargs["details"]},
    )
    assert diag is not None and "页签恢复" in diag["reason"]


def test_next05_accepts_verified_native_ime_and_wda_app_background(monkeypatch):
    monkeypatch.setattr(care_keyboard, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    lab = SimpleNamespace(record=Mock())
    evaluate = AsyncMock(side_effect=[dict(x=0, y=0, h=700), dict(offset=0, h=420)])
    evaluate.tap_field = AsyncMock()
    evaluate.native_ime_probe = AsyncMock(return_value={"native_selection": True, "unsent": True, "bound": True})
    evaluate.test_composition = None
    evaluate.test_rotation = AsyncMock(return_value=True)
    evaluate.app_background_cycle = AsyncMock(return_value={"app_background_verified": True, "left_safari": True})
    evaluate.background_cycle = None
    chat = AsyncMock(
        side_effect=[
            dict(x=3, y=4, n=1),
            [330, 370, True],
            True,
            True,
            True,
            [True, True, 1],
        ]
    )
    asyncio.run(care_keyboard.keyboard(lab, "ios_real_safari", {}, evaluate, chat))
    kwargs = lab.record.call_args.kwargs
    assert kwargs["候选不误发"] is True
    assert kwargs["后台恢复"] is True
    assert kwargs["details"]["native_candidate_verified"] is True
    assert kwargs["details"]["app_background_verified"] is True


def test_iphone_mcp_native_background_cycle_and_ime_probe(monkeypatch):
    monkeypatch.setattr(iphone_mcp, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    udid = "00008110-ABCDEF123456"
    safari_status = (
        f"Controls iPhone: {udid} (iPhone)\n"
        "Connected via: USB (1)\nLocked: no\n"
        "Foreground app: Safari (com.apple.mobilesafari)"
    )
    home_status = (
        f"Controls iPhone: {udid} (iPhone)\n"
        "Connected via: USB (1)\nLocked: no\n"
        "Foreground app: SpringBoard (com.apple.springboard)"
    )

    calls = []

    async def fake_call(name, **kwargs):
        calls.append((name, kwargs))
        if name == "iphone_status":
            return home_status if len([c for c in calls if c[0] == "iphone_status"]) == 2 else safari_status
        return "ok"

    lifecycle = asyncio.run(iphone_mcp.native_app_background_cycle(fake_call, udid, AsyncMock(return_value=True)))
    assert lifecycle["app_background_verified"] is True
    assert lifecycle["left_safari"] is True
    assert lifecycle["returned_to_safari"] is True

    async def fake_ime_call(name, **kwargs):
        if name == "iphone_status":
            return safari_status
        return "ok"

    chat_probe = AsyncMock(side_effect=[True, {"bound": True, "unsent": True}, True])
    ime_res = asyncio.run(iphone_mcp.native_ime_candidate_probe(fake_ime_call, udid, "QA12345", chat_probe))
    assert ime_res == {"bound": True, "unsent": True, "native_selection": True, "channel": "iphone_mcp_wda"}


# ---------------------------------------------------------------------------
# 7. P1 · UX-02: screen-reader phase audit preserves existing failures
# ---------------------------------------------------------------------------


def test_ux02_screen_reader_audit_requires_os_transcript_and_preserves_failures():
    phases = {
        "queue": {"phase": "queue", "live_region_count": 1, "nonempty_live_regions": 0},
        "error": {"phase": "error", "live_region_count": 1, "focus_error_refs": 0},
        "correction": {"phase": "correction", "live_region_count": 1, "focus_error_refs": 0},
    }
    dom_only = care_access.evaluate_screen_reader_receipt(phases)
    assert dom_only["all_phases_captured"] is True
    assert dom_only["os_sr_verified"] is False
    assert dom_only["receipt_verdict"] is None

    with_nvda = care_access.evaluate_screen_reader_receipt(
        phases,
        os_transcript={
            "engine": "nvda",
            "queue": "waiting",
            "error": "rate limit",
            "correction": "cleared",
            "os_sr_verified": True,
        },
    )
    assert with_nvda["os_sr_verified"] is True
    assert with_nvda["receipt_verdict"] is True


# ---------------------------------------------------------------------------
# 8. Companion checks CARE-UI, MEM-07, MEM-08 stay isolated from 43 RETEST set
# ---------------------------------------------------------------------------


def test_companion_receipt_metadata_excludes_retest_43():
    for case in ("CARE-UI", "MEM-07", "MEM-08"):
        meta = care_contract.companion_receipt_metadata(case, {"checked": True})
        assert meta["companion_receipt"] is True
        assert meta["in_retest_43"] is False
        assert care_contract.is_companion_case(case) is True

    with pytest.raises(ValueError, match="43 RETEST"):
        care_contract.companion_receipt_metadata("RBA-08", {})


# ---------------------------------------------------------------------------
# 9. Sports News EV-002 & EV-003: per-image binding distinguishing not_loaded / failed / timed_out
# ---------------------------------------------------------------------------


def test_news_visible_images_distinguishes_loaded_failed_not_loaded_and_timed_out():
    all_loaded = news_evidence.audit_visible_images(
        {
            "pending_visible_images": 0,
            "visible_images": [{"index": 0, "status": "loaded", "complete": True, "natural_width": 640}],
        }
    )
    assert all_loaded["verdict"] is True and all_loaded["loaded"] == 1

    failed = news_evidence.audit_visible_images(
        {
            "pending_visible_images": 0,
            "visible_images": [
                {"index": 0, "status": "loaded", "complete": True, "natural_width": 640},
                {"index": 1, "status": "failed", "complete": True, "natural_width": 0},
            ],
        }
    )
    assert failed["verdict"] is False and failed["failed"] == 1

    not_loaded = news_evidence.audit_visible_images(
        {
            "pending_visible_images": 1,
            "observation_timed_out": False,
            "visible_images": [{"index": 0, "status": "not_loaded", "complete": False, "natural_width": 0}],
        }
    )
    assert not_loaded["verdict"] is None and not_loaded["not_loaded"] == 1 and not_loaded["timed_out"] == 0

    timed_out = news_evidence.audit_visible_images(
        {
            "pending_visible_images": 1,
            "observation_timed_out": True,
            "visible_images": [{"index": 0, "status": "timed_out", "complete": False, "natural_width": 0}],
        }
    )
    assert timed_out["verdict"] is None and timed_out["timed_out"] == 1 and timed_out["observation_timed_out"] is True
