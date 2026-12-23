"""VNext.13: Runtime Controlled Self-Heal, Flaky Discrimination, Circuit Breaker, & Full-Stack Repro Pack tests."""

from __future__ import annotations

import ast
import asyncio

import pytest

from app.core.exceptions import APIException
from app.qa_agent import orchestrator_service
from app.qa_agent.orchestrator import execute_frozen_plan, understand_and_plan
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.primitives import PackV2ScenarioExecutor
from app.qa_agent.repro_pack import (
    build_fullstack_repro_pack,
    compute_defect_fingerprint,
    deduplicate_defects,
    export_playwright_repro_script,
)
from app.qa_agent.resilience import CircuitBreaker, classify_infra_failure, run_with_flaky_discrimination
from app.qa_agent.runtime_heal import attempt_runtime_self_heal, build_pack_patch_diff


def test_runtime_self_heal_pack_fallback_and_semantic_ranking():
    dom = [
        {"tag": "button", "aria_label": "Submit Order", "text": "Submit Order"},
        {"tag": "button", "data_testid": "cancel-btn", "text": "Cancel"},
    ]
    res = attempt_runtime_self_heal(
        ".old-submit-btn",
        "Click submit order button",
        dom,
        fallback_selectors=['button[aria-label="Submit Order"]'],
        page_ref="checkout",
        control_ref="submit_btn",
    )
    assert res.healed is True
    assert res.heal_status == "SELF_HEALED_PENDING_REVIEW"
    assert res.review_required is True
    assert res.selected_selector == 'button[aria-label="Submit Order"]'
    assert res.proposal is not None
    assert res.proposal.source == "pack_fallback"
    assert res.proposal.auto_mutated_disk is False
    assert len(res.proposal.audit_proof) == 64

    # Without fallback, live DOM semantic scoring prefers data-testid > #id > aria-label
    dom_sem = [
        {"tag": "button", "data_testid": "submit-order", "text": "Submit Order"},
        {"tag": "button", "id": "cancel-order", "text": "Cancel"},
        {"tag": "button", "aria_label": "Help", "text": "Help", "visible": False},
    ]
    sem = attempt_runtime_self_heal(
        ".legacy-submit",
        "Click submit order button",
        dom_sem,
        page_ref="checkout",
        control_ref="submit_order",
    )
    assert sem.healed is True
    assert sem.heal_status == "SELF_HEALED_PENDING_REVIEW"
    assert sem.review_required is True
    assert sem.selected_selector == '[data-testid="submit-order"]'
    assert sem.proposal is not None
    assert sem.proposal.source == "dom_semantic_match"
    assert sem.proposal.confidence >= 0.75

    patch = build_pack_patch_diff(sem.proposal)
    assert patch["target_file"] == "ui_map.yaml"
    assert patch["auto_mutated_disk"] is False
    assert patch["review_required"] is True


def test_runtime_self_heal_rejects_ambiguous_ties_and_low_confidence_fail_closed():
    # Ambiguous competing candidates must fail closed
    ambiguous_dom = [
        {"tag": "button", "data_testid": "submit-order-primary", "text": "Submit Order"},
        {"tag": "button", "data_testid": "submit-order-secondary", "text": "Submit Order"},
    ]
    amb = attempt_runtime_self_heal(".legacy-submit", "Click submit order button", ambiguous_dom)
    assert amb.healed is False
    assert amb.heal_status == "NOT_HEALED"
    assert amb.proposal is None
    assert "ambiguous_top_candidates" in amb.rejected_reason

    # Low confidence unrelated DOM must fail closed
    unrelated_dom = [
        {"tag": "button", "data_testid": "sign-out", "text": "Sign Out"},
    ]
    low = attempt_runtime_self_heal(".legacy-submit", "Click submit order button", unrelated_dom)
    assert low.healed is False
    assert "low_confidence" in low.rejected_reason

    # Repeating list items with identical synthesized selector allowed only when allow_multi_match=True
    feed_dom = [
        {"tag": "a", "classes": ["article-card"], "text": "Latest article update 1", "href": "/news/1"},
        {"tag": "a", "classes": ["article-card"], "text": "Latest article update 2", "href": "/news/2"},
    ]
    strict = attempt_runtime_self_heal(".old-article-card", "Inspect article card link", feed_dom)
    assert strict.healed is False and "ambiguous_top_candidates" in strict.rejected_reason

    multi = attempt_runtime_self_heal(
        ".old-article-card",
        "Inspect article card link",
        feed_dom,
        allow_multi_match=True,
    )
    assert multi.healed is True and multi.selected_selector == "a.article-card"


def test_flaky_discrimination_safety_and_circuit_breaker():
    async def run():
        # 1. Clean 1st-attempt pass -> STABLE_PASS
        r_stable = await run_with_flaky_discrimination(
            lambda: asyncio.sleep(0, result={"outcome": "PASS"}),
            step_id="S-STABLE",
            max_retries=2,
        )
        assert r_stable["classification"] == "STABLE_PASS"
        assert r_stable["flaky"] is False
        assert r_stable["attempts"] == 1

        # 2. Fail attempt 1, pass attempt 2 -> FLAKY (never masked as STABLE_PASS!)
        async def flaky_step(attempt: int):
            if attempt == 1:
                return {"outcome": "FAIL", "reason": "transient_dom_race"}
            return {"outcome": "PASS"}

        r_flaky = await run_with_flaky_discrimination(flaky_step, step_id="S-FLAKY", max_retries=2)
        assert r_flaky["outcome"] == "PASS"
        assert r_flaky["classification"] == "FLAKY"
        assert r_flaky["flaky"] is True
        assert r_flaky["review_required"] is True
        assert r_flaky["attempts"] == 2

        # 3. Deterministic fail after all retries
        r_fail = await run_with_flaky_discrimination(
            lambda: asyncio.sleep(0, result={"outcome": "FAIL", "reason": "wrong_price"}),
            step_id="S-FAIL",
            max_retries=1,
        )
        assert r_fail["outcome"] == "FAIL"
        assert r_fail["classification"] == "DETERMINISTIC_FAIL"
        assert r_fail["attempts"] == 2

        # 4. Hard safety rule: mutating steps NEVER retry
        mutate_calls: list[int] = []

        async def mutate_step():
            mutate_calls.append(1)
            return {"outcome": "FAIL", "reason": "write_assertion_failed"}

        r_mut = await run_with_flaky_discrimination(
            mutate_step,
            step_id="S-MUTATE",
            max_retries=3,
            is_mutating=True,
        )
        assert len(mutate_calls) == 1
        assert r_mut["attempts"] == 1
        assert r_mut["mutating_retry_suppressed"] is True
        assert r_mut["classification"] == "DETERMINISTIC_FAIL"

        # 5. Fault-injection PASS containing 503 evidence must NOT trip circuit breaker
        cb_safe = CircuitBreaker(failure_threshold=1)
        r_fault_pass = await run_with_flaky_discrimination(
            lambda: asyncio.sleep(0, result={"outcome": "PASS", "evidence": {"status_code": 503}}),
            step_id="S-FAULT-PASS",
            circuit_breaker=cb_safe,
        )
        assert r_fault_pass["classification"] == "STABLE_PASS"
        assert cb_safe.is_open() is False

        # 6. CircuitBreaker trips on 2 consecutive infra failures and short-circuits subsequent steps as BLOCKED
        cb = CircuitBreaker(failure_threshold=2)
        r_i1 = await run_with_flaky_discrimination(
            lambda: asyncio.sleep(0, result={"outcome": "FAIL", "reason": "HTTP 502 Bad Gateway"}),
            step_id="S-I1",
            max_retries=0,
            circuit_breaker=cb,
        )
        assert r_i1["outcome"] == "BLOCKED" and r_i1["classification"] == "INFRA_BLOCKED"
        assert cb.is_open() is False

        r_i2 = await run_with_flaky_discrimination(
            lambda: asyncio.sleep(0, result={"outcome": "FAIL", "reason": "ERR_CONNECTION_REFUSED"}),
            step_id="S-I2",
            max_retries=0,
            circuit_breaker=cb,
        )
        assert r_i2["outcome"] == "BLOCKED" and r_i2["classification"] == "INFRA_BLOCKED"
        assert cb.is_open() is True

        ran_after_open: list[bool] = []

        async def should_not_run():
            ran_after_open.append(True)
            return {"outcome": "PASS"}

        r_i3 = await run_with_flaky_discrimination(should_not_run, step_id="S-I3", circuit_breaker=cb)
        assert ran_after_open == []
        assert r_i3["outcome"] == "BLOCKED"
        assert r_i3["attempts"] == 0
        assert r_i3["reason"].startswith("CIRCUIT_BREAKER_OPEN:")
        assert cb.snapshot()["short_circuited_count"] == 1

    asyncio.run(run())

    # Classifier checks for DNS & Auth expiration
    is_dns, dns_cat, _ = classify_infra_failure(reason="net::ERR_NAME_NOT_RESOLVED")
    assert is_dns and dns_cat == "DNS_FAILURE"
    is_auth, auth_cat, _ = classify_infra_failure(reason="AUTH_SESSION_EXPIRED while fetching feed")
    assert is_auth and auth_cat == "AUTH_SESSION_EXPIRED"


def test_defect_fingerprint_dedup_playwright_export_and_redacted_repro_pack():
    fp1 = compute_defect_fingerprint(
        pack_slug="demo-webapp",
        target_ref="news-audit",
        outcome="FAIL",
        reason="QA5-ab12cd34 failed at 2026-12-23T10:00:01Z for uuid 123e4567-e89b-12d3-a456-426614174000",
        endpoint_or_url="https://example.org/api/articles/987654?ts=1734948000",
    )
    fp2 = compute_defect_fingerprint(
        pack_slug="demo-webapp",
        target_ref="news-audit",
        outcome="FAIL",
        reason="QA5-ff99ee88 failed at 2026-12-24T11:30:45Z for uuid 987e6543-e21b-12d3-a456-426614174999",
        endpoint_or_url="https://example.org/api/articles/112233?ts=1735034400",
    )
    assert fp1 == fp2 and len(fp1) == 64

    # Distinct HTTP codes must stay distinct
    fp_404 = compute_defect_fingerprint(pack_slug="demo-webapp", target_ref="api", reason="HTTP 404 not found")
    fp_500 = compute_defect_fingerprint(pack_slug="demo-webapp", target_ref="api", reason="HTTP 500 internal error")
    assert fp_404 != fp_500

    dedup = deduplicate_defects(
        [
            {"target_ref": "news-audit", "outcome": "FAIL", "reason": "broken image id=1001"},
            {"target_ref": "news-audit", "outcome": "FAIL", "reason": "broken image id=2002"},
            {"target_ref": "checkout", "outcome": "FAIL", "reason": "button missing", "fingerprint": fp1},
        ],
        existing_fingerprints=[fp1],
        pack_slug="demo-webapp",
    )
    assert dedup["new_count"] == 1
    assert dedup["duplicate_count"] == 2
    assert dedup["new_defects"][0]["dedup_status"] == "NEW"
    sources = {d["duplicate_source"] for d in dedup["duplicate_defects"]}
    assert sources == {"intra_run", "historical"}

    # Playwright repro script must be valid Python and strip all secrets/PII
    script = export_playwright_repro_script(
        pack_slug="demo-webapp",
        target_url="https://example.org/login?token=super_secret_token_999",
        steps=[
            {"action": "fill", "selector": "#email", "value": "tester@example.com"},
            {"action": "click", "selector": '[data-testid="submit-order"]', "title": "Submit"},
            {"action": "audit_images", "title": "Audit images"},
        ],
        assertion_summary="Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdef123456 failed",
        known_secrets=["MY_CUSTOM_SECRET_42"],
    )
    ast.parse(script)
    assert "super_secret_token_999" not in script
    assert "tester@example.com" not in script
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in script
    assert "MY_CUSTOM_SECRET_42" not in script

    repro = build_fullstack_repro_pack(
        {
            "session_id": "orch-keep-me-1234",
            "pack_slug": "demo-webapp",
            "environment": "test",
            "plan_digest": "a" * 64,
            "release_verdict": "NO_GO",
            "findings": [{"target_ref": "news", "outcome": "FAIL", "reason": "image broken"}],
        },
        target_url="https://example.org/news",
        network_events=[{"url": "https://example.org/api", "headers": {"Authorization": "Bearer secret_abc_123456"}}],
        console_errors=["Leak phone 13812345678 in log"],
        ws_frames=[{"direction": "in", "payload": {"token": "ws_secret_999", "event": "ping"}}],
        known_secrets=["secret_abc_123456"],
    )
    assert repro["session_id"] == "orch-keep-me-1234"
    assert len(repro["pack_proof"]) == 64
    assert repro["redaction"]["redacted"] is True
    assert "secret_abc_123456" not in str(repro)
    assert "13812345678" not in str(repro)
    assert "ws_secret_999" not in str(repro)


def test_orchestrator_resilience_repro_pack_and_api_wiring():
    pack = discover_packs()["demo-webapp"]
    orchestrator_service.clear_sessions()

    # 1. Plan & run a session where step 1 self-heals and step 2 is flaky
    session = understand_and_plan(
        pack,
        "执行账号隔离与单页断网",
        client_targets=["desktop_chromium"],
        clarifications={"confirm_stateful_scope": "confirm_execute"},
    )
    assert session.state == "PLAN_FROZEN"

    async def healing_navigate(ctx):
        heal = attempt_runtime_self_heal(
            ".stale-nav",
            "Open support panel",
            [{"tag": "button", "data_testid": "support-panel", "text": "Support Panel"}],
        )
        return {
            "outcome": "PASS",
            "evidence": {
                "url": "https://example.org/support",
                "self_heal": heal.proposal.model_dump(mode="json") if heal.proposal else None,
            },
        }

    async def ok_step(_ctx):
        return {"outcome": "PASS"}

    executor = PackV2ScenarioExecutor(
        {
            "navigate": healing_navigate,
            "fault_inject": ok_step,
            "audit_isolation": ok_step,
            "verify_teardown": ok_step,
        }
    )
    done = asyncio.run(
        execute_frozen_plan(
            pack,
            session,
            expected_plan_digest=session.plan_digest,
            scenario_executor=executor,
            human_confirmed=True,
        )
    )
    assert done.state == "REPORT"
    assert done.report is not None
    assert done.report["release_verdict"] == "GO"
    assert done.report["resilience"]["review_required"] is True
    assert len(done.report["resilience"]["self_heal_events"]) == 1
    assert done.report["resilience"]["self_heal_events"][0]["heal_status"] == "SELF_HEALED_PENDING_REVIEW"
    repro_pack = done.report["repro_pack"]
    assert len(repro_pack["pack_proof"]) == 64
    ast.parse(repro_pack["playwright_repro_script"])

    # 2. Circuit breaker tripped during execution -> verdict NEEDS_INFO (NOT false NO_GO!)
    cb = CircuitBreaker(failure_threshold=1)

    async def infra_503(_ctx):
        return {"outcome": "FAIL", "reason": "HTTP 503 Service Unavailable"}

    executor_cb = PackV2ScenarioExecutor(
        {
            "navigate": infra_503,
            "fault_inject": ok_step,
            "audit_isolation": ok_step,
            "verify_teardown": ok_step,
        }
    )
    blocked = asyncio.run(
        execute_frozen_plan(
            pack,
            session,
            expected_plan_digest=session.plan_digest,
            scenario_executor=executor_cb,
            human_confirmed=True,
            circuit_breaker=cb,
        )
    )
    assert blocked.report is not None
    assert blocked.report["release_verdict"] == "NEEDS_INFO"
    assert cb.is_open() is True
    assert cb.snapshot()["short_circuited_count"] >= 1

    # 3. Service facade & FastAPI OpenAPI wiring for GET /{session_id}/repro-pack
    created = orchestrator_service.create_plan(
        project_id=10,
        pack_slug="demo-webapp",
        instruction="只读核验首页与未知新功能布局",
    )
    sid = created["session_id"]

    # Before execution -> 409 REPRO_PACK_NOT_READY
    with pytest.raises(APIException) as exc_not_ready:
        orchestrator_service.get_repro_pack(project_id=10, session_id=sid)
    assert exc_not_ready.value.http_status == 409

    # Cross-project access -> 404
    with pytest.raises(APIException) as exc_other:
        orchestrator_service.get_repro_pack(project_id=99, session_id=sid)
    assert exc_other.value.http_status == 404

    # Execute & retrieve repro pack
    orchestrator_service.run_frozen_session(
        project_id=10,
        session_id=sid,
        plan_digest=created["plan_digest"],
        react_runner=lambda _p, _g: asyncio.sleep(0, result={"outcome": "PASS"}),
    )
    fetched = orchestrator_service.get_repro_pack(project_id=10, session_id=sid)
    assert fetched["session_id"] == sid
    assert len(fetched["pack_proof"]) == 64

    from app.main import app as fastapi_app

    paths = set(fastapi_app.openapi()["paths"].keys())
    assert "/api/v1/qa-agent/orchestrate/{session_id}/repro-pack" in paths
