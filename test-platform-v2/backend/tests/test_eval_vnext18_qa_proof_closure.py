"""VNext.18: Newcomer RBAC, Dynamic Project Packs, Single-Env Preflight & Senior QA Proof-of-Testing Closure Tests."""

from __future__ import annotations

from unittest.mock import patch

import httpx

from app.core.security import create_access_token, hash_password, password_token_version
from app.models.project import Project, ProjectMember
from app.models.rbac import Permission, Role, RolePermission, UserRole
from app.models.user import User
from app.qa_agent import acceptance_engine, governance_store


def _make_newcomer_tester(db_session, *, username: str = "newcomer_qa") -> tuple[User, dict[str, str], int]:
    """Create a fresh self-registered tester user (NO admin role) who owns their own project."""
    pwd_hash = hash_password("Newcomer!2026")
    user = User(
        username=username,
        email=f"{username}@example.org",
        password=pwd_hash,
        nickname="Newcomer QA",
        status=1,
    )
    db_session.add(user)
    db_session.flush()

    # Give only minimal tester permissions (not '*' and not project:manage / ai_config:manage / execution:manage)
    role = db_session.query(Role).filter_by(code="tester_v18").first()
    if role is None:
        role = Role(code="tester_v18", name="Tester V18")
        db_session.add(role)
        db_session.flush()
        for code in ("mission:list", "mission:execute", "ai_config:view", "project:self_create"):
            perm = db_session.query(Permission).filter_by(code=code).first()
            if perm is None:
                perm = Permission(code=code, name=code, type="button")
                db_session.add(perm)
                db_session.flush()
            db_session.add(RolePermission(role_id=role.id, permission_id=perm.id))
        db_session.flush()
    db_session.add(UserRole(user_id=user.id, role_id=role.id, project_id=0))

    proj = Project(code=f"proj-{username}", name=f"{username} Project", owner_id=user.id, status=1)
    db_session.add(proj)
    db_session.flush()
    db_session.add(ProjectMember(project_id=proj.id, user_id=user.id))
    db_session.commit()

    token = create_access_token(user.id, {"pwdv": password_token_version(pwd_hash)})
    headers = {"Authorization": f"Bearer {token}", "X-Project-Id": str(proj.id)}
    return user, headers, proj.id


def test_p0_1_newcomer_owner_rbac_and_dynamic_pack_flow(client, db_session):
    """Self-registered project owner gets zero 403s on environments, dynamic packs, safety & sandbox probes."""
    _, headers, _ = _make_newcomer_tester(db_session, username="qa_owner_v18")

    # 1. Create target environment (requires project:manage -> allowed for project owner!)
    r_env = client.post(
        "/api/v1/environments",
        json={
            "name": "Test5 Staging",
            "env_type": "test",
            "base_url": "https://staging.demo-app.example",
            "is_production": False,
        },
        headers=headers,
    )
    assert r_env.status_code == 200, r_env.text

    # 2. Create a brand-new dynamic DB-only Pack (POST /qa-agent/packs)
    r_pack = client.post(
        "/api/v1/qa-agent/packs",
        json={
            "slug": "nova-vip-app",
            "display_name": "Nova VIP App",
            "description": "Dynamic onboarding pack",
            "environments": {
                "test": {
                    "name": "test",
                    "is_production": False,
                    "web_url": "https://staging.demo-app.example",
                    "api_url": "https://api-staging.demo-app.example",
                }
            },
            "target_boundary": {
                "allowed_origins": [
                    "https://staging.demo-app.example",
                    "https://api-staging.demo-app.example",
                ],
                "denied_paths": ["/pay", "/withdraw", "/refund"],
            },
            "auth_profiles": [
                {"name": "vip_member", "kind": "http_login", "secret_ref": "${SECRET:VIP_MEMBER_TOKEN}"}
            ],
        },
        headers=headers,
    )
    assert r_pack.status_code == 201, r_pack.text
    pack_data = r_pack.json()["data"]
    assert pack_data["slug"] == "nova-vip-app"
    assert pack_data["db_bound"] is True
    assert len(pack_data["auth_profiles"]) == 1

    # 3. Dynamic DB pack appears FIRST in GET /packs ahead of disk demo packs!
    r_list = client.get("/api/v1/qa-agent/packs", headers=headers)
    assert r_list.status_code == 200
    packs = r_list.json()["data"]
    assert packs[0]["slug"] == "nova-vip-app"

    # 4. Update safety guardrails & auth profiles via PUT /packs/{slug}/safety
    r_safety = client.put(
        "/api/v1/qa-agent/packs/nova-vip-app/safety",
        json={
            "denied_paths": ["/pay", "/withdraw", "/refund", "/billing/charge"],
            "allowed_origins": ["https://staging.demo-app.example"],
            "auth_profiles": [
                {"name": "vip_member", "kind": "http_login", "secret_ref": "${SECRET:VIP_MEMBER_TOKEN}"},
                {"name": "free_guest", "kind": "anonymous_http"},
            ],
        },
        headers=headers,
    )
    assert r_safety.status_code == 200, r_safety.text
    assert "/billing/charge" in r_safety.json()["data"]["target_boundary"]["denied_paths"]
    assert len(r_safety.json()["data"]["auth_profiles"]) == 2

    # 5. Dynamic DB pack resolves seamlessly in /orchestrate/plan & /canary/validate & /sandbox-probe
    r_plan = client.post(
        "/api/v1/qa-agent/orchestrate/plan",
        json={
            "pack_slug": "nova-vip-app",
            "instruction": "只读检查 VIP 权益页首屏可用性",
            "environment": "test",
        },
        headers=headers,
    )
    assert r_plan.status_code == 200, r_plan.text

    r_probe = client.post(
        "/api/v1/qa-agent/sandbox-probe",
        json={
            "pack_slug": "nova-vip-app",
            "environment": "test",
            "code": (
                'emit_trace("probe-ok", thought="standalone probe", '
                'action={"kind": "assert"}, observation={"ok": True}, duration_ms=5)\n'
                'print("sandbox ok")\n'
            ),
        },
        headers=headers,
    )
    assert r_probe.status_code == 200, r_probe.text
    probe_data = r_probe.json()["data"]
    assert probe_data["outcome"] == "PASS"
    assert probe_data["session_id"].startswith("probe-")

    # 6. Non-project-owner admin approval permission STILL denied (no RBAC leak!)
    r_denied = client.post(
        "/api/v1/qa-agent/packs",
        json={"slug": "x", "display_name": "X"},
        headers={**headers, "X-Project-Id": "999999"},
    )
    assert r_denied.status_code in (403, 404)


def test_p0_4_single_env_preflight_isolated_from_pack_placeholders(db_session):
    """Explicit urls in run_onboarding_preflight must NOT merge unreachable pack placeholder URLs."""
    called_urls: list[str] = []

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        return httpx.Response(200, text="<html><body>OK</body></html>")

    factory = lambda t: httpx.Client(transport=httpx.MockTransport(_mock_transport), timeout=t)
    pf = governance_store.run_onboarding_preflight(
        db_session,
        project_id=1,
        pack_slug="demo-webapp",
        environment="test",
        urls={"web_url": "https://my-only-target.example.org"},
        denied_paths=["/pay", "/withdraw", "/refund"],
        client_factory=factory,
    )
    assert pf["ok"] is True
    reach = next(c for c in pf["checks"] if c["key"] == "reachability")
    assert reach["ok"] is True
    assert len(reach["details"]) == 1
    assert reach["details"][0]["url"] == "https://my-only-target.example.org"
    assert called_urls == ["https://my-only-target.example.org"]


def test_p1_3_onboarding_document_and_openapi_parser(client, db_session, admin_user, auth_headers):
    """POST /onboarding/import-doc parses Markdown PRD & OpenAPI specs with auto-redline & dev_status."""
    prd_md = """
    # v17.0.0 VIP 会员订阅需求
    1. 未登录用户访问 VIP 权益页应正确展示权益对比与登录引导
    2. VIP 会员支付订阅接口 /pay/subscribe 严禁在自动化中触发真实扣款（高危红线）
    3. 会员专属高清线路解锁接口（开发中，待后端联调）
    """
    r_prd = client.post(
        "/api/v1/qa-agent/onboarding/import-doc",
        json={"filename": "vip_v17_prd.md", "content": prd_md},
        headers=auth_headers,
    )
    assert r_prd.status_code == 200, r_prd.text
    prd_data = r_prd.json()["data"]
    assert prd_data["source_type"] == "prd_markdown"
    assert prd_data["redline_count"] >= 1
    assert any(p["dev_status"] == "IN_DEVELOPMENT" for p in prd_data["requirement_points"])

    openapi_yaml = """
openapi: 3.0.3
info:
  title: Demo VIP API
  version: 17.0.0
paths:
  /api/v1/vip/benefits:
    get:
      summary: 查询 VIP 权益列表
  /api/v1/pay/subscribe:
    post:
      summary: 创建 VIP 支付订单
"""
    r_api = client.post(
        "/api/v1/qa-agent/onboarding/import-doc",
        json={"filename": "vip-openapi.yaml", "content": openapi_yaml},
        headers=auth_headers,
    )
    assert r_api.status_code == 200, r_api.text
    api_data = r_api.json()["data"]
    assert api_data["source_type"] == "openapi"
    assert len(api_data["endpoints"]) == 2
    assert api_data["redline_count"] == 1
    assert any(e["path"] == "/api/v1/pay/subscribe" and e["redline"] is True for e in api_data["endpoints"])


def test_senior_qa_full_proof_of_testing_closed_loop(client, db_session):
    """Full G1-G7 loop: Generate -> Block fake GO -> Review Freeze -> Execute -> Manual Verify -> GO -> Report."""
    _, headers, project_id = _make_newcomer_tester(db_session, username="senior_proof_qa")

    # Setup environment & version
    client.post(
        "/api/v1/environments",
        json={"name": "VIP Test Env", "env_type": "test", "base_url": "https://vip-test.example.org"},
        headers=headers,
    )
    r_ver = client.post(
        "/api/v1/qa-agent/versions",
        json={"version_code": "v17.0.0", "title": "v17.0.0 VIP 会员功能验收", "pack_slug": "demo-webapp"},
        headers=headers,
    )
    assert r_ver.status_code == 200
    version_id = r_ver.json()["data"]["id"]

    # 1. Before any eval revision, GO is strictly BLOCKED (NO_EVAL_REVISION)
    r_block_0 = client.post(
        f"/api/v1/qa-agent/versions/{version_id}/signoff",
        json={"status": "GO", "sign_note": "attempt empty GO"},
        headers=headers,
    )
    assert r_block_0.status_code == 409
    assert "READINESS_GATE_BLOCKED" in r_block_0.text

    # 2. Generate Rev 1 with 1 redline guardrail, 1 interactive VIP UI/role case, and 1 IN_DEVELOPMENT case
    r_gen = client.post(
        "/api/v1/qa-agent/eval-revisions/generate",
        json={
            "pack_slug": "demo-webapp",
            "version_code": "v17.0.0",
            "version_id": version_id,
            "requirements": [
                {"point_id": "REQ-01", "text": "VIP 开通支付接口 /pay/vip/subscribe 严禁自动化扣费", "priority": "P0", "dev_status": "READY"},
                {"point_id": "REQ-02", "text": "未登录与普通用户访问 VIP 权益页正常展示并防越权", "priority": "P0", "dev_status": "READY"},
                {"point_id": "REQ-03", "text": "VIP 专属无广告播放接口（开发中）", "priority": "P1", "dev_status": "IN_DEVELOPMENT"},
            ],
            "selected_playbooks": [],
            "include_historical_defects": False,
        },
        headers=headers,
    )
    assert r_gen.status_code == 200, r_gen.text
    rev = r_gen.json()["data"]
    revision_id = rev["revision_id"]
    assert rev["review_status"] == "DRAFT"

    # Readiness must block GO for both EVAL_NOT_REVIEWED and ZERO_EXECUTIONS
    r_ready_1 = client.get(f"/api/v1/qa-agent/versions/{version_id}/readiness", headers=headers)
    assert r_ready_1.status_code == 200
    gate_codes_1 = {g["code"] for g in r_ready_1.json()["data"]["blocking_gates"]}
    assert "EVAL_NOT_REVIEWED" in gate_codes_1
    assert "ZERO_EXECUTIONS" in gate_codes_1

    # 3. Review Freeze (DRAFT -> REVIEWED_FROZEN)
    r_review = client.post(
        f"/api/v1/qa-agent/eval-revisions/{revision_id}/review",
        json={"note": "评审确认：覆盖 VIP 红线、交互防越权与开发中待联调项"},
        headers=headers,
    )
    assert r_review.status_code == 200, r_review.text
    assert r_review.json()["data"]["review_status"] == "REVIEWED_FROZEN"
    assert r_review.json()["data"]["reviewed_by"] == "senior_proof_qa"

    # 4. Execute Rev 1 against mocked reachable target:
    #    - REQ-01 (redline guardrail) -> PASS (real SandboxHttpGuard block proof!)
    #    - FUNC-ADMIN-CONFIG-LOCK (require_etag) -> PASS when ETag header present
    #    - REQ-02 + atomic lifecycle/UI/admin/cross cases -> NEEDS_VERIFY (NEVER fake PASS!)
    #    - REQ-03 (in-development) -> PENDING_BACKEND
    def _ok_transport(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text="<html><body>VIP Benefits</body></html>",
            headers={"strict-transport-security": "max-age=31536000", "etag": '"v1"'},
        )

    ok_factory = lambda t: httpx.Client(transport=httpx.MockTransport(_ok_transport), timeout=t)
    orig_exec = acceptance_engine.execute_eval_revision

    def _patched_exec(*args, **kwargs):
        kwargs["client_factory"] = ok_factory
        return orig_exec(*args, **kwargs)

    with patch.object(acceptance_engine, "execute_eval_revision", side_effect=_patched_exec):
        r_exec = client.post(
            f"/api/v1/qa-agent/eval-revisions/{revision_id}/execute",
            json={"mode": "full", "environment": "test", "version_id": version_id},
            headers=headers,
        )
    assert r_exec.status_code == 200, r_exec.text
    exec_data = r_exec.json()["data"]
    assert exec_data["round_summary"]["round_no"] == 1
    total_cases = len(exec_data["revision"]["cases"])
    assert total_cases >= 18
    assert exec_data["round_summary"]["executed_count"] == total_cases
    assert exec_data["round_summary"]["reused_pass_count"] == 0
    # Only REQ-01 has evidence. The home page ETag does not prove a configuration lock.
    assert exec_data["round_summary"]["passed"] == 1
    assert exec_data["round_summary"]["pending_backend"] == 1
    assert exec_data["round_summary"]["needs_verify"] + exec_data["round_summary"]["blocked"] == total_cases - 2
    assert exec_data["trace_count"] == total_cases
    eval_sid = exec_data["session_id"]

    # Verify evalexec session integrates seamlessly with feedback-candidates, repro-pack, release-decision & sandbox-probe (0 HTTP 500s!)
    assert client.get(f"/api/v1/qa-agent/orchestrate/{eval_sid}/feedback-candidates", headers=headers).status_code == 200
    assert client.get(f"/api/v1/qa-agent/orchestrate/{eval_sid}/repro-pack", headers=headers).status_code == 200
    assert client.get(f"/api/v1/qa-agent/orchestrate/{eval_sid}/release-decision", headers=headers).status_code == 200
    r_sess_probe = client.post(
        f"/api/v1/qa-agent/orchestrate/{eval_sid}/sandbox-probe",
        json={"code": 'print("evalexec probe ok")'},
        headers=headers,
    )
    assert r_sess_probe.status_code == 200, r_sess_probe.text
    assert r_sess_probe.json()["data"]["outcome"] == "BLOCKED"
    cases_by_id = {c["case_id"]: c for c in exec_data["revision"]["cases"]}
    assert cases_by_id["FUNC-REQ-01"]["status"] == "PASS"
    assert cases_by_id["FUNC-REQ-01"]["evidence_source"] == "AUTO"
    assert cases_by_id["FUNC-REQ-02"]["status"] == "BLOCKED"
    assert "AUTH_MISSING" in cases_by_id["FUNC-REQ-02"]["evidence_note"]
    assert cases_by_id["FUNC-REQ-03"]["status"] == "PENDING_BACKEND"
    # Verify Senior QA PR-P atomic lifecycle, payment sandbox, single-surface UI & admin-console cases
    for exp_id in (
        "FUNC-LIFE-ACTIVE",
        "FUNC-LIFE-EXPIRED",
        "FUNC-LIFE-TIME-TZ",
        "FUNC-LIFE-RENEWAL",
        "FUNC-LIFE-PAY-SANDBOX",
        "FUNC-LIFE-SWITCH-HYGIENE",
        "FUNC-LIFE-ERROR-FALLBACK",
        "FUNC-UI-HEADER-BADGE",
        "FUNC-UI-CARD-CTA",
        "FUNC-UI-BIZ-SURFACE",
        "FUNC-UI-PC-H5-I18N",
        "FUNC-ADMIN-GRANT-REVOKE",
        "FUNC-ADMIN-CONFIG-LOCK",
        "FUNC-ADMIN-AUDIT-RBAC",
        "FUNC-ADMIN-SESSION-MUTEX",
    ):
        assert exp_id in cases_by_id
        expected_st = "NEEDS_VERIFY"
        assert cases_by_id[exp_id]["status"] == expected_st
    assert len(exec_data["revision"]["clarification_questions"]) >= 4

    # Round 2 in incremental mode must transparently report reused_pass_count == 1 (only re-runs non-PASS cases)
    with patch.object(acceptance_engine, "execute_eval_revision", side_effect=_patched_exec):
        r_exec_inc = client.post(
            f"/api/v1/qa-agent/eval-revisions/{revision_id}/execute",
            json={"mode": "incremental", "environment": "test", "version_id": version_id},
            headers=headers,
        )
    assert r_exec_inc.status_code == 200
    assert r_exec_inc.json()["data"]["round_summary"]["reused_pass_count"] == 1
    assert r_exec_inc.json()["data"]["round_summary"]["executed_count"] == total_cases - 1

    # GO is blocked by BOTH NEEDS_REAL_VERIFICATION and IN_DEV_PENDING_BACKEND!
    r_ready_2 = client.get(f"/api/v1/qa-agent/versions/{version_id}/readiness", headers=headers)
    ready_2 = r_ready_2.json()["data"]
    assert ready_2["can_go"] is False
    gate_codes_2 = {g["code"] for g in ready_2["blocking_gates"]}
    assert "NEEDS_REAL_VERIFICATION" in gate_codes_2
    assert "IN_DEV_PENDING_BACKEND" in gate_codes_2

    # 5. QA manually verifies all NEEDS_VERIFY & PENDING_BACKEND cases -> Readiness flips to GO!
    for c in exec_data["revision"]["cases"]:
        if c["status"] in ("NEEDS_VERIFY", "PENDING_BACKEND", "BLOCKED"):
            cid = c["case_id"]
            r_manual = client.post(
                f"/api/v1/qa-agent/eval-revisions/{revision_id}/cases/{cid}/manual-verify",
                json={"status": "MANUAL_PASS", "evidence_note": f"已实测核验 {cid}", "screenshot_ref": f"evidence://{cid}.png"},
                headers=headers,
            )
            assert r_manual.status_code == 200, r_manual.text
            assert r_manual.json()["data"]["case"]["status"] == "MANUAL_PASS"
            assert r_manual.json()["data"]["case"]["evidence_source"] == "MANUAL"

    r_ready_3 = client.get(f"/api/v1/qa-agent/versions/{version_id}/readiness", headers=headers)
    ready_3 = r_ready_3.json()["data"]
    assert ready_3["can_go"] is True
    assert ready_3["recommended_verdict"] == "GO"
    assert ready_3["blocking_gates"] == []

    # 6. Now GO signoff SUCCEEDS!
    r_go = client.post(
        f"/api/v1/qa-agent/versions/{version_id}/signoff",
        json={"status": "GO", "sign_note": "全量用例通过（1 AI 实跑 + 1 人工复核），准予发布"},
        headers=headers,
    )
    assert r_go.status_code == 200, r_go.text
    assert r_go.json()["data"]["status"] == "GO"

    # 7. Deliverable Acceptance Report contains complete JSON + Markdown + 64-char digest
    r_rep = client.get(f"/api/v1/qa-agent/versions/{version_id}/acceptance-report", headers=headers)
    assert r_rep.status_code == 200, r_rep.text
    rep = r_rep.json()["data"]
    assert len(rep["report_digest"]) == 64
    assert "版本验收交付报告：v17.0.0" in rep["markdown"]
    assert "FUNC-REQ-01" in rep["markdown"]
    assert "MANUAL_PASS" in rep["markdown"]
    assert rep["version"]["status"] == "GO"
    _ = project_id


def test_prn_batch_playbook_execution_with_real_failure_and_root_cause(client, db_session):
    """Batch execution with playbooks must never 500 when ETag/security-header checks FAIL and record root-cause cards."""
    _, headers, _ = _make_newcomer_tester(db_session, username="prn_batch_qa")
    client.post(
        "/api/v1/environments",
        json={"name": "Batch Test Env", "env_type": "test", "base_url": "https://batch-test.example.org"},
        headers=headers,
    )
    r_ver = client.post(
        "/api/v1/qa-agent/versions",
        json={"version_code": "v17.1.0", "title": "批量执行根因下钻回归", "pack_slug": "demo-webapp"},
        headers=headers,
    )
    version_id = r_ver.json()["data"]["id"]

    r_gen = client.post(
        "/api/v1/qa-agent/eval-revisions/generate",
        json={
            "pack_slug": "demo-webapp",
            "version_code": "v17.1.0",
            "version_id": version_id,
            "requirements": [
                {"point_id": "REQ-01", "text": "支付接口 /pay/subscribe 红线阻断", "priority": "P0", "dev_status": "READY"},
            ],
            "selected_playbooks": ["security_baseline", "concurrency_idempotency"],
            "include_historical_defects": False,
        },
        headers=headers,
    )
    assert r_gen.status_code == 200, r_gen.text
    revision_id = r_gen.json()["data"]["revision_id"]
    assert client.post(f"/api/v1/qa-agent/eval-revisions/{revision_id}/review", json={"note": "ok"}, headers=headers).status_code == 200

    # Mock target returning 200 WITHOUT security headers and WITHOUT ETag -> must trigger real FAIL + root-cause card (HTTP 200, zero 500!)
    def _bare_transport(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body>Bare</body></html>", headers={})

    bare_factory = lambda t: httpx.Client(transport=httpx.MockTransport(_bare_transport), timeout=t)
    orig_exec = acceptance_engine.execute_eval_revision

    def _patched_exec(*args, **kwargs):
        kwargs["client_factory"] = bare_factory
        return orig_exec(*args, **kwargs)

    with patch.object(acceptance_engine, "execute_eval_revision", side_effect=_patched_exec):
        r_exec = client.post(
            f"/api/v1/qa-agent/eval-revisions/{revision_id}/execute",
            json={"mode": "incremental", "environment": "test", "version_id": version_id},
            headers=headers,
        )
    assert r_exec.status_code == 200, r_exec.text
    summary = r_exec.json()["data"]["round_summary"]
    assert summary["failed"] >= 1
    assert summary["passed"] >= 1
    assert summary["needs_verify"] >= 1
    failed_cases = [c for c in r_exec.json()["data"]["revision"]["cases"] if c["status"] == "FAIL"]
    assert len(failed_cases) >= 1
    assert failed_cases[0]["root_cause_card"] is not None
    assert failed_cases[0]["root_cause_card"]["root_cause_summary"]


def test_prp_pack_cross_collision_and_clarification_checklist():
    """PR-P cross-collides generic pack business_rules with stateful/admin requirements and emits clarifications."""
    from app.qa_agent.eval_revision import generate_eval_suite

    sample_rules = [
        {"id": "DEMO-ADS-01", "title": "中场广告关闭后恢复", "detail": "广告活动关闭需核验画面恢复", "aliases": ["广告"]},
        {"id": "DEMO-MIRROR-01", "title": "多镜像 node 投放", "detail": "多站点共享后端按 node 头区分", "aliases": ["镜像"]},
        {"id": "DEMO-ADMIN-01", "title": "运营后台互斥会话", "detail": "后台请求需携带 Referer 并在结束时登出", "aliases": ["后台"]},
    ]
    rev = generate_eval_suite(
        pack_slug="demo-webapp",
        version_code="v17.0.0",
        requirements="1. VIP 会员权益生效与过期展示\n2. 运营后台管理 VIP 配置",
        selected_playbooks=[],
        pack_business_rules=sample_rules,
    )
    assert set(rev.pack_rules_applied) == {"DEMO-ADS-01", "DEMO-MIRROR-01", "DEMO-ADMIN-01"}
    cross_ids = {c.case_id for c in rev.cases if c.dimension == "domain_cross"}
    assert cross_ids == {"CROSS-DEMO-ADS-01", "CROSS-DEMO-MIRROR-01", "CROSS-DEMO-ADMIN-01"}
    assert any(q.question_id == "CLR-SPEC-01" and q.severity == "BLOCKER" for q in rev.clarification_questions)
    assert any(q.question_id == "CLR-TIME-01" for q in rev.clarification_questions)
    assert any(q.question_id == "CLR-ADMIN-01" for q in rev.clarification_questions)
