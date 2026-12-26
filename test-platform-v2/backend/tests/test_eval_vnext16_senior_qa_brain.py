"""VNext.16: Senior QA Brain (7 Playbooks, Eval Rev1->Rev2 Diff, Root-Cause Drilldown, Defect Ledger & Dual Attribution)."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.qa_agent import governance_store
from app.qa_agent.adversarial_playbooks import (
    evaluate_optimistic_lock,
    evaluate_security_response,
    evaluate_unicode_nfc_nfd,
    list_all_playbooks,
    match_adversarial_playbooks,
    run_controlled_rate_limit_probe,
)
from app.qa_agent.code_sandbox import CodeActSandboxRunner, SandboxHttpGuard
from app.qa_agent.defect_ledger import build_historical_retest_queue, reconcile_version_defect_ledger
from app.qa_agent.dual_attribution import (
    HostResourceSnapshot,
    ReferenceProbeSnapshot,
    TargetMetricsSnapshot,
    attribute_load_or_ratelimit,
)
from app.qa_agent.eval_revision import diff_eval_revisions, generate_eval_suite, select_execution_scope
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.prod_canary import CanarySnapshot, ProdCanaryOrchestrator, format_canary_tag
from app.qa_agent.root_cause_drilldown import MAX_DRILLDOWN_STEPS, run_root_cause_drilldown


# ── B1: 7 Senior QA Adversarial Playbooks ───────────────────────────────────


def test_seven_adversarial_playbooks_and_deterministic_evaluators():
    all_pbs = list_all_playbooks()
    assert len(all_pbs) == 8
    assert {p.playbook_id for p in all_pbs} == {
        "security_baseline",
        "concurrency_consistency",
        "i18n_rtl_unicode",
        "input_boundary_idempotency",
        "session_isolation_resilience",
        "visual_media_above_fold",
        "controlled_rate_limit",
        "entitlement_lifecycle_ui",
    }

    matched = match_adversarial_playbooks(
        "验证阿拉伯语 RTL、客服切号草稿隔离、并发配置 ETag 乐观锁和限流 429",
        changed_files=["src/i18n/ar.json", "src/api/config_update.py"],
    )
    top_ids = {m.playbook.playbook_id for m in matched[:4]}
    assert "i18n_rtl_unicode" in top_ids or "concurrency_consistency" in top_ids

    # Security response evaluator detects missing headers, weak cookies, and stacktrace leak
    sec = evaluate_security_response(
        status_code=422,
        headers={"Content-Type": "application/json"},
        body_text='Traceback (most recent call last):\n  File "/srv/app/main.py", line 42',
        set_cookie_headers=["session=abc; Path=/"],
        is_https=True,
    )
    assert sec["ok"] is False
    joined = " | ".join(sec["findings"])
    assert "Strict-Transport-Security" in joined
    assert "Content-Security-Policy" in joined
    assert "HttpOnly" in joined
    assert "STACKTRACE_LEAK" in joined

    # Optimistic lock evaluator
    assert evaluate_optimistic_lock(headers={"ETag": '"v12"'})["ok"] is True
    assert evaluate_optimistic_lock(headers={}, json_body={"data": {"name": "cfg"}})["ok"] is False

    # Unicode NFC/NFD equivalence
    assert evaluate_unicode_nfc_nfd("caf\u00e9", "cafe\u0301")["ok"] is True

    # Controlled rate-limit stops IMMEDIATELY on first 429 & forbids real prod account
    with pytest.raises(PermissionError, match="RATE_LIMIT_PROD_REAL_ACCOUNT_FORBIDDEN"):
        run_controlled_rate_limit_probe(
            lambda _i: {"status_code": 200},
            is_production=True,
            actor_canary_owned=False,
        )

    calls: list[int] = []

    def _mock_send(seq: int) -> dict:
        calls.append(seq)
        if seq == 5:
            return {"status_code": 429, "headers": {"Retry-After": "10", "X-Request-Id": "req-429-xyz"}}
        return {"status_code": 200, "headers": {}}

    rl = run_controlled_rate_limit_probe(_mock_send, max_requests=20, is_production=True, actor_canary_owned=True)
    assert rl["hit_429"] is True
    assert rl["first_429_window_count"] == 5
    assert rl["stopped_immediately_on_429"] is True
    assert calls == [1, 2, 3, 4, 5]
    assert rl["retry_after"] == "10"
    assert rl["request_id"] == "req-429-xyz"


# ── B2: Structured Eval Suite & Rev1 -> Rev2 3-Way Incremental Diff ─────────


def test_eval_suite_coverage_and_rev1_to_rev2_three_way_diff():
    rev1 = generate_eval_suite(
        pack_slug="demo-webapp",
        version_code="v3.0.0",
        requirements=[
            {"point_id": "REQ-01", "text": "用户登录后消息列表加载成功", "priority": "P0", "expected_oracle": {"status": 200}},
            {"point_id": "REQ-02", "text": "配置保存返回 ETag 防止并发覆盖", "priority": "P1", "expected_oracle": {"etag": True}},
            {"point_id": "REQ-03", "text": "临时活动横幅展示", "priority": "P2", "expected_oracle": {"visible": True}},
        ],
        selected_playbooks=["security_baseline"],
    )
    assert rev1.coverage.total_points == 3
    assert rev1.coverage.covered_points == 3
    assert rev1.coverage.coverage_rate == 1.0
    assert len(rev1.revision_proof) == 64

    # Mark REQ-01 & REQ-02 as PASS in Rev 1 with evidence
    rev1_executed = rev1.model_copy(
        update={
            "cases": [
                c.model_copy(update={"status": "PASS", "inherited_evidence": {"run_id": "r-rev1"}})
                if c.requirement_ref in ("REQ-01", "REQ-02")
                else c
                for c in rev1.cases
            ]
        }
    )

    # Rev 2: REQ-01 unchanged, REQ-02 oracle modified, REQ-03 removed, REQ-04 added!
    rev2 = diff_eval_revisions(
        rev1_executed,
        new_requirements=[
            {"point_id": "REQ-01", "text": "用户登录后消息列表加载成功", "priority": "P0", "expected_oracle": {"status": 200}},
            {
                "point_id": "REQ-02",
                "text": "配置保存返回 ETag 且过期写入返回 412",
                "priority": "P1",
                "expected_oracle": {"etag": True, "stale_status": 412},
            },
            {"point_id": "REQ-04", "text": "阿拉伯语 RTL 320px 零水平溢出", "priority": "P1", "expected_oracle": {"rtl": True}},
        ],
        selected_playbooks=["security_baseline"],
    )
    assert rev2.revision == 2
    by_req = {c.requirement_ref: c for c in rev2.cases if c.requirement_ref}
    assert by_req["REQ-01"].diff_status == "UNCHANGED"
    assert by_req["REQ-01"].status == "PASS"
    assert by_req["REQ-01"].inherited_evidence == {"run_id": "r-rev1"}

    assert by_req["REQ-02"].diff_status == "MODIFIED"
    assert by_req["REQ-02"].status == "STALE_NEED_RETEST"
    assert by_req["REQ-02"].previous_oracle == {"etag": True}
    assert by_req["REQ-02"].oracle == {"etag": True, "stale_status": 412}

    assert by_req["REQ-03"].diff_status == "DEPRECATED"
    assert by_req["REQ-03"].blocks_release is False

    assert by_req["REQ-04"].diff_status == "ADDED"
    assert by_req["REQ-04"].status == "NOT_RUN"

    inc = select_execution_scope(rev2, mode="incremental")
    assert "FUNC-REQ-02" in inc["selected_case_ids"]
    assert "FUNC-REQ-04" in inc["selected_case_ids"]
    assert "FUNC-REQ-01" in inc["inherited_pass_skipped_ids"]
    assert "FUNC-REQ-03" in inc["deprecated_archived_ids"]

    full = select_execution_scope(rev2, mode="full")
    assert "FUNC-REQ-01" in full["selected_case_ids"]
    assert "FUNC-REQ-03" not in full["selected_case_ids"]


# ── B3: Bounded 3-Step Autonomous Root-Cause Drilldown ──────────────────────


def test_autonomous_root_cause_drilldown_bounded_and_redacted():
    card = run_root_cause_drilldown(
        case_id="PB-SEC-05",
        title="422 畸形 JSON 防栈泄露检查",
        failure_reason="422 response leaked internal traceback",
        http_status=422,
        response_headers={"X-Request-Id": "req-998", "Authorization": "Bearer TOP_SECRET_JWT_XYZ"},
        response_body='Traceback (most recent call last): File "/app/routes.py" token=TOP_SECRET_JWT_XYZ',
        config_snapshot_fetcher=lambda: {"debug_mode": True, "api_key": "TOP_SECRET_JWT_XYZ"},
        evidence_refs=["artifact://trace-1"],
        known_secrets=["TOP_SECRET_JWT_XYZ"],
    )
    assert len(card.diagnostic_steps) <= MAX_DRILLDOWN_STEPS
    assert card.root_cause_category == "VALIDATION_SCHEMA_OR_TRACE_LEAK"
    assert card.severity == "P0"
    assert card.fix_suggestion
    assert "TOP_SECRET_JWT_XYZ" not in json.dumps(card.model_dump(mode="json"))
    assert len(card.card_proof) == 64

    etag_card = run_root_cause_drilldown(
        case_id="PB-CONC-01",
        title="并发配置乐观锁检查",
        failure_reason="ETag header missing on config save",
        http_status=200,
        response_headers={"Content-Type": "application/json"},
    )
    assert etag_card.root_cause_category == "MISSING_OPTIMISTIC_LOCK"


# ── B4: Cross-Version Defect Ledger Auto-Retest & 3-Column Quality Ledger ───


def test_cross_version_defect_ledger_three_column_reconciliation(db_session):
    # Version 1 records 2 OPEN defects
    v1_ledger = reconcile_version_defect_ledger(
        db_session,
        project_id=1,
        pack_slug="demo-webapp",
        version_id="v1.0.0",
        current_findings=[
            {"fingerprint": "fp-fixed-0001", "severity": "P0", "title": "旧版越权漏洞", "root_cause": "缺少租户校验"},
            {"fingerprint": "fp-still-0002", "severity": "P1", "title": "配置接口缺 ETag", "root_cause": "未输出 ETag 头"},
        ],
    )
    assert len(v1_ledger.new_defects) == 2

    # When starting Version 2, auto-retest queue pulls both historical OPEN defects
    queue = build_historical_retest_queue(db_session, project_id=1, pack_slug="demo-webapp")
    assert len(queue) == 2
    assert {q.oracle["historical_defect_fingerprint"] for q in queue} == {"fp-fixed-0001", "fp-still-0002"}

    # Version 2 execution: fp-fixed-0001 passed retest, fp-still-0002 still fails, fp-new-0003 newly found!
    v2_ledger = reconcile_version_defect_ledger(
        db_session,
        project_id=1,
        pack_slug="demo-webapp",
        version_id="v2.0.0",
        current_findings=[
            {"fingerprint": "fp-still-0002", "severity": "P1", "title": "配置接口缺 ETag", "root_cause": "仍无 ETag 头"},
            {"fingerprint": "fp-new-0003", "severity": "P1", "title": "320px 窄屏水平溢出", "fix_suggestion": "overflow-x-hidden"},
        ],
        verified_passed_fingerprints=["fp-fixed-0001"],
    )
    assert [d.fingerprint for d in v2_ledger.verified_fixed] == ["fp-fixed-0001"]
    assert [d.fingerprint for d in v2_ledger.still_reproducible] == ["fp-still-0002"]
    assert [d.fingerprint for d in v2_ledger.new_defects] == ["fp-new-0003"]
    assert "VERIFIED_FIXED" in v2_ledger.markdown_report
    assert "STILL_REPRODUCIBLE" in v2_ledger.markdown_report
    assert "NEW_DEFECT" in v2_ledger.markdown_report
    assert len(v2_ledger.ledger_proof) == 64


# ── B5: Dual-Side Attribution Engine ────────────────────────────────────────


def test_dual_side_attribution_prevents_false_server_blame():
    # 1. Host saturated or external reference degraded -> CLIENT_OR_PROXY_SATURATION
    client_sat = attribute_load_or_ratelimit(
        target=TargetMetricsSnapshot(
            endpoint="/api/v1/messages",
            latencies_ms=[2100, 2400, 2600],
            status_distribution={"200": 3},
        ),
        reference=ReferenceProbeSnapshot(latencies_ms=[1200, 1500, 1800], error_count=2, total_count=5),
        host=HostResourceSnapshot(cpu_percent=92.0, available_mem_mb=512.0),
    )
    assert client_sat.verdict == "CLIENT_OR_PROXY_SATURATION"
    assert client_sat.host_guard_tripped is True

    # 2. Reference & host healthy, target misses expected 429 window -> RATE_LIMIT_MISSING_OR_CHANGED
    rl_drift = attribute_load_or_ratelimit(
        target=TargetMetricsSnapshot(
            endpoint="/api/v1/send",
            latencies_ms=[40, 50, 60],
            status_distribution={"200": 20},
            first_429_at=None,
            expected_429_window=10,
        ),
        reference=ReferenceProbeSnapshot(latencies_ms=[30, 35, 40], error_count=0, total_count=10),
        host=HostResourceSnapshot(cpu_percent=25.0, available_mem_mb=2048.0),
    )
    assert rl_drift.verdict == "RATE_LIMIT_MISSING_OR_CHANGED"

    # 3. Reference & host healthy, target P95 spikes & 5xx -> SERVER_BOTTLENECK
    srv_slow = attribute_load_or_ratelimit(
        target=TargetMetricsSnapshot(
            endpoint="/api/v1/search",
            latencies_ms=[1800, 2200, 2900],
            status_distribution={"200": 8, "503": 2},
        ),
        reference=ReferenceProbeSnapshot(latencies_ms=[45, 50, 55], error_count=0, total_count=10),
        host=HostResourceSnapshot(cpu_percent=20.0, available_mem_mb=4096.0),
    )
    assert srv_slow.verdict == "SERVER_BOTTLENECK"
    assert len(srv_slow.attribution_proof) == 64


# ── Stage 1 Capstone Verification: Hot-Plugged Multi-Role Real-Time Pack ───


def test_stage1_capstone_external_multirole_pack_end_to_end(client, db_session, admin_user, auth_headers, monkeypatch, tmp_path):
    """Stage 1 Go/No-Go Capstone: hot-plugged external multi-role pack running full Senior QA workflow."""
    pack_dir = tmp_path / "ext-realtime-desk"
    pack_dir.mkdir(parents=True)
    (pack_dir / "project.yaml").write_text(
        """
slug: ext-realtime-desk
display_name: External Multi-Role Realtime Desk
pack_version: v2
environments:
  test:
    name: test
    is_production: false
    web_url: https://desk-test.example.org
    api_url: https://api-test.example.org
  prod:
    name: prod
    is_production: true
    prod_write_mode: CONTROLLED_CANARY
    web_url: https://desk.example.org
    api_url: https://api.example.org
target_boundary:
  allowed_origins:
    - https://desk-test.example.org
    - https://api-test.example.org
    - https://desk.example.org
    - https://api.example.org
  prod_origins:
    - https://desk.example.org
    - https://api.example.org
""",
        encoding="utf-8",
    )
    (pack_dir / "actors.yaml").write_text(
        """
actors:
  visitor_canary:
    actor_id: visitor_canary
    role: member
    canary_owned: true
  agent_canary:
    actor_id: agent_canary
    role: staff
    canary_owned: true
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("QA_AGENT_PACKS_DIR", str(tmp_path))
    ext_pack = discover_packs()["ext-realtime-desk"]

    # 1. Seed a historical v1 defect so v2 retests it
    reconcile_version_defect_ledger(
        db_session,
        project_id=1,
        pack_slug="ext-realtime-desk",
        version_id="v1.0.0",
        current_findings=[
            {"fingerprint": "fp-desk-old-1", "severity": "P0", "title": "访客切号草稿串号", "root_cause": "未清空本地缓存"}
        ],
    )
    db_session.commit()

    # 2. Generate Rev 1 eval suite via REST API (auto-injects adversarial playbooks + historical defect retest!)
    r_gen = client.post(
        "/api/v1/qa-agent/eval-revisions/generate",
        json={
            "pack_slug": "ext-realtime-desk",
            "version_code": "v2.0.0",
            "requirements": "1. 多角色访客与客服实时消息零串号；2. 客服配置保存具备 ETag 乐观锁；3. 支持阿拉伯语 RTL 布局",
            "changed_files": ["src/chat/RoomSocket.ts", "src/settings/DeskConfig.tsx"],
            "include_historical_defects": True,
        },
        headers=auth_headers,
    )
    assert r_gen.status_code == 200
    rev1 = r_gen.json()["data"]
    assert rev1["coverage"]["coverage_rate"] == 1.0
    assert any(c["case_id"].startswith("RETEST-01") for c in rev1["cases"])
    assert len(rev1["selected_playbooks"]) >= 2

    # 3. Run Code-Act sandbox probe + Controlled Prod Canary write/cleanup with 0 residue
    sb_runner = CodeActSandboxRunner(
        SandboxHttpGuard(allowed_origins=["https://api.example.org"]),
        timeout_seconds=5,
    )
    sb_res = sb_runner.run(
        'emit_trace("desk-ws-probe", thought="Verify WS frame schema", action={"kind": "ws_check"}, observation={"ok": True})',
        run_id="desk-sb-1",
    )
    assert sb_res.outcome == "PASS"

    prod_messages: dict[str, str] = {"real-ticket-1": "customer"}

    def _probe() -> CanarySnapshot:
        c = [k for k, v in prod_messages.items() if v == "visitor_canary"]
        n = [k for k, v in prod_messages.items() if v != "visitor_canary"]
        return CanarySnapshot(total_count=len(prod_messages), canary_account_count=len(c), canary_ids=c, non_canary_ids=n)

    canary_res = asyncio.run(
        ProdCanaryOrchestrator().execute(
            ext_pack,
            environment="prod",
            run_id="desk-can-1",
            actor_id="visitor_canary",
            payload={"body": f"ping {format_canary_tag('desk-can-1')}"},
            human_confirmed=True,
            read_probe=_probe,
            write_action=lambda _tag, _p: (prod_messages.__setitem__("can-msg-1", "visitor_canary") or ["can-msg-1"]),
            cleanup_action=lambda ids: [prod_messages.pop(i, None) for i in ids],
        )
    )
    assert canary_res.status == "CLEAN_PASS"
    assert canary_res.zero_residue_verified is True

    # 4. Run autonomous root-cause drilldown via REST API for a real simulated failure
    r_rc = client.post(
        "/api/v1/qa-agent/diagnostics/root-cause",
        json={
            "case_id": "PB-CONC-01",
            "title": "客服配置并发保存缺 ETag",
            "failure_reason": "ETag header missing causing silent overwrite risk",
            "http_status": 200,
            "response_headers": {"Content-Type": "application/json"},
        },
        headers=auth_headers,
    )
    assert r_rc.status_code == 200
    rc_card = r_rc.json()["data"]
    assert rc_card["root_cause_category"] == "MISSING_OPTIMISTIC_LOCK"

    # 5. Reconcile v2 defect ledger via REST API -> verifies old bug fixed + new ETag bug recorded!
    r_rec = client.post(
        "/api/v1/qa-agent/defect-ledger/reconcile",
        json={
            "pack_slug": "ext-realtime-desk",
            "version_id": "v2.0.0",
            "current_findings": [
                {
                    "fingerprint": "fp-desk-etag-new",
                    "severity": "P1",
                    "title": rc_card["title"],
                    "root_cause": rc_card["root_cause_summary"],
                    "fix_suggestion": rc_card["fix_suggestion"],
                }
            ],
            "verified_passed_fingerprints": ["fp-desk-old-1"],
        },
        headers=auth_headers,
    )
    assert r_rec.status_code == 200
    ledger = r_rec.json()["data"]
    assert len(ledger["verified_fixed"]) == 1
    assert len(ledger["new_defects"]) == 1

    # 6. Persist whitebox trace steps to DB
    governance_store.append_run_traces(
        db_session,
        project_id=1,
        session_id="desk-capstone-sess-1",
        steps=sb_res.trace_steps,
    )
    db_session.commit()
    trace_out = governance_store.list_run_traces(db_session, project_id=1, session_id="desk-capstone-sess-1")
    assert trace_out["total_steps"] == 1
