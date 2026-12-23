"""VNext.11 Task 2: Generic Platform Primitives Layer & PackV2ScenarioExecutor tests."""

from __future__ import annotations

import asyncio

from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.primitives import (
    PackV2ScenarioExecutor,
    audit_accessibility_phases,
    audit_notification_channel,
    audit_review_bundle_separation,
    audit_translation_correspondence,
    audit_visible_media,
    evaluate_mobile_keyboard_and_lifecycle,
    run_concurrent_race,
    validate_fault_receipt,
    verify_account_isolation,
    verify_batch_scope,
    verify_race_digest,
)


def test_multi_actor_race_seals_digest_and_detects_tampering():
    log: list[str] = []

    async def prepare(_marks):
        log.clear()

    async def fire(mark):
        log.append(mark)

    async def observe(marks):
        order = [marks.index(m) for m in log if m in marks]
        return {"actor_a": list(order), "actor_b": list(order), "staff": list(order)}

    report = asyncio.run(
        run_concurrent_race(
            binding={"batch": "b1", "scenario": "race", "client": "desktop_chromium"},
            prepare=prepare,
            fire_a=fire,
            fire_b=fire,
            observe=observe,
            tag_prefix="RUN1",
            trials=3,
        )
    )
    assert verify_race_digest(report, expected_trials=3) is True
    assert report["trials"][2]["views"]["staff"] == [1, 0]

    # Tampering must fail closed
    tampered = {**report, "trials": report["trials"][:2]}
    assert verify_race_digest(tampered, expected_trials=3) is False


def test_account_isolation_primitive_fail_closed_behavior():
    clean = verify_account_isolation(
        before_surface={"old_body": 0, "old_draft": 0, "old_summary": 0, "loaded_avatars": ["https://cdn/b.png"]},
        after_surface={"old_body": 0, "old_draft": 0, "old_summary": 0, "loaded_avatars": ["https://cdn/b.png"]},
        owner_avatars=["https://cdn/a.png"],
        stale_surface={"old_marker_leaked": 0, "late_reply_leaked": 0, "summary_or_draft_leaked": 0},
        unread_pair=[2, 2],
    )
    assert clean["outcome"] == "PASS"

    leaked = verify_account_isolation(
        before_surface={"old_body": 0, "old_draft": 0, "old_summary": 0},
        after_surface={"old_body": 0, "old_draft": 0, "old_summary": 0},
        stale_surface={"late_reply_leaked": 1},
        unread_pair=[2, 2],
    )
    assert leaked["outcome"] == "FAIL" and leaked["direct_leak"] is True

    unknown_draft = verify_account_isolation(
        before_surface={"old_body": 0, "old_draft": 0, "old_summary": 0},
        after_surface={"old_body": 0, "old_draft": 0, "old_summary": 0, "unknown_nonempty_draft": True},
        unread_pair=[2, 2],
    )
    assert unknown_draft["outcome"] == "BLOCKED" and unknown_draft["unknown_nonempty_draft_preserved"] is True


def test_fault_injection_validator_blocks_prod_and_ticket_substitution():
    valid_offline = validate_fault_receipt(
        "page_offline",
        {
            "offline_mechanism": "safari_frame_offline",
            "page_offline_supported": True,
            "offline_verified": True,
            "restored_online": True,
            "pending_observed": True,
            "delivery_count_after_restore": 1,
            "device_network_modified": False,
            "ticket_fault_substituted": False,
        },
    )
    assert valid_offline["outcome"] == "PASS"

    prod = validate_fault_receipt("page_offline", {}, is_production=True)
    assert prod["outcome"] == "BLOCKED" and prod["reason"] == "PROD_FAULT_FORBIDDEN"

    sub = validate_fault_receipt(
        "page_offline",
        {"offline_mechanism": "ticket", "ticket_fault_substituted": True},
    )
    assert sub["outcome"] == "FAIL"


def test_mobile_native_primitive_separates_tab_restore_from_app_background():
    tab_only = evaluate_mobile_keyboard_and_lifecycle(
        {
            "keyboard_unobscured": True,
            "rotated_layout": True,
            "tab_restored": True,
            "app_background_verified": False,
            "native_candidate_verified": False,
            "composition": {"unsent": True},
        }
    )
    assert tab_only["outcome"] == "BLOCKED"
    assert tab_only["tab_restored_only"] is True
    assert tab_only["checks"]["app_background_recovered"] is None

    full_native = evaluate_mobile_keyboard_and_lifecycle(
        {
            "keyboard_unobscured": True,
            "rotated_layout": True,
            "app_background_verified": True,
            "native_candidate_verified": True,
            "composition": {"unsent": True},
        }
    )
    assert full_native["outcome"] == "PASS"


def test_generic_evidence_auditors():
    assert audit_visible_media([{"status": "failed", "complete": True, "natural_width": 0}])["outcome"] == "FAIL"
    assert (
        audit_visible_media([{"status": "pending", "complete": False}], observation_timed_out=True)["timed_out"] == 1
    )
    offscreen_lazy = audit_visible_media(
        [
            {"status": "loaded", "complete": True, "natural_width": 400, "in_viewport": True},
            {"status": "not_loaded", "complete": False, "in_viewport": False},
        ]
    )
    assert offscreen_lazy["outcome"] == "PASS" and offscreen_lazy["offscreen_not_loaded"] == 1
    assert audit_notification_channel({"matched": 0, "shown": 0, "trusted_click": 0}, dom_toast_clicked=True)[
        "system_notification_verified"
    ] is False
    a11y = audit_accessibility_phases(
        {"queue": {}, "error": {}, "correction": {}},
        queue_perceived=False,
        error_linked=False,
        focus_preserved=True,
    )
    assert a11y["outcome"] == "FAIL" and a11y["checks"]["os_screen_reader_receipt"] is None

    tr = audit_translation_correspondence(
        expected_code="pt-BR",
        sent_code="pt-BR",
        source_text="travando no celular",
        incoming_internal="手机卡顿",
        outbound_draft="请换源",
        outbound_preview="Troque o sinal no celular.",
        visitor_received=["travando no celular", "Troque o sinal no celular."],
    )
    assert tr["outcome"] == "NEEDS_BILINGUAL_REVIEW" and tr["bilingual_adjudication_required"] is True

    bundle = audit_review_bundle_separation(
        {
            "desktop_chromium": {"client": "desktop_chromium", "proof": "p1", "evidence_sha256": "d1"},
            "android_real_chrome": {"client": "android_real_chrome", "proof": "p1", "evidence_sha256": "d2"},
        }
    )
    assert bundle["separated"] is False

    assert verify_batch_scope("h1", "h1", ["A", "B"], ["A"])["valid"] is False


def test_pack_v2_scenario_executor_runs_demo_pack_and_enforces_teardown():
    pack = discover_packs()["demo-webapp"]
    executed: list[str] = []

    async def ok_handler(ctx):
        executed.append(ctx["step"]["id"])
        return {"outcome": "PASS", "evidence": {"control": ctx["ui_control"]}}

    executor = PackV2ScenarioExecutor(
        {
            "navigate": ok_handler,
            "fault_inject": ok_handler,
            "audit_isolation": ok_handler,
            "verify_teardown": ok_handler,
        }
    )
    report = asyncio.run(
        executor.execute(pack, "multi-actor-isolation-demo", batch_hash="batch-v11", client_target="desktop_chromium")
    )
    assert report["outcome"] == "PASS"
    assert report["teardown_verified"] is True
    assert executed == ["S1-OPEN-SUPPORT", "S2-OFFLINE-SEND", "S3-SWITCH-AUDIT", "T1-VERIFY-CLEANUP"]

    # If teardown fails, overall outcome MUST NOT remain PASS
    async def fail_teardown(ctx):
        return {"outcome": "BLOCKED", "reason": "dirty session remained"}

    executor.register("verify_teardown", fail_teardown)
    blocked = asyncio.run(
        executor.execute(pack, "multi-actor-isolation-demo", batch_hash="batch-v11")
    )
    assert blocked["outcome"] == "BLOCKED" and blocked["teardown_verified"] is False

    # Handler exception must still trigger teardown and fail closed (BLOCKED)
    teardown_called = []

    async def boom(_ctx):
        raise RuntimeError("transient driver crash")

    async def record_teardown(_ctx):
        teardown_called.append(True)
        return {"outcome": "PASS"}

    executor.register("fault_inject", boom)
    executor.register("verify_teardown", record_teardown)
    crashed = asyncio.run(
        executor.execute(pack, "multi-actor-isolation-demo", batch_hash="batch-v11")
    )
    assert crashed["outcome"] == "BLOCKED"
    assert teardown_called == [True]
    assert any(s["reason"] == "handler_error:RuntimeError" for s in crashed["steps"])
