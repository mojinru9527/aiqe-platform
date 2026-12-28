"""V5 regression tests for trust boundaries, using real stores and local transports."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.core.exceptions import APIException
from app.models.qa_governance import QaDefectLedger
from app.qa_agent import acceptance_engine as acceptance
from app.qa_agent import governance_store as store
from app.qa_agent import service
from app.qa_agent.engine.executors import build_react_runner
from app.qa_agent.engine.runtime import AgentRuntime
from app.qa_agent.eval_revision import EvalCaseItem, generate_eval_suite
from app.qa_agent.pack_loader import discover_packs, interpolate


def _revision(db, cases, frozen=False):
    scope = dict(project_id=1, pack_slug="demo-webapp", version_code="v5.0")
    version = store.create_release_version(db, **scope, title="Trust checks")
    revision = generate_eval_suite(pack_slug="demo-webapp", version_code="v5.0", requirements="检查首页")
    revision.cases = cases
    if frozen:
        revision.review_status = "REVIEWED_FROZEN"
    saved = store.save_eval_revision(db, **scope, version_id=version["id"], revision_dict=revision.model_dump(mode="json"))
    return version["id"], saved["revision_id"]


def test_all_endpoints_must_pass_and_home_etag_is_not_lock_evidence(db_session):
    cases = [
        EvalCaseItem(case_id="PB-CONC-01", title="Optimistic lock", oracle={"require_etag": True}),
        EvalCaseItem(case_id="PB-SEC-01", title="Protected", oracle={"target_paths": ["/private", "/second"]}),
        EvalCaseItem(case_id="SIX", title="All endpoints", oracle={
            "verifiability": "http_endpoint", "target_paths": [f"/p{i}" for i in range(6)],
        }),
    ]
    _, rid = _revision(db_session, cases, frozen=True)
    seen = []

    def handle(request):
        seen.append(request.url.path)
        status = {"/private": 401, "/p5": 404}.get(request.url.path, 200)
        return httpx.Response(status, headers={"ETag": "cdn"}, text=request.url.path)

    result = acceptance.execute_eval_revision(
        db_session, project_id=1, revision_id=rid, target_url="https://app.example.test",
        client_factory=lambda _: httpx.Client(transport=httpx.MockTransport(handle)), use_llm_root_cause=False,
    )
    assert [c["status"] for c in result["revision"]["cases"]] == ["NEEDS_VERIFY", "FAIL", "FAIL"]
    assert "/p5" in seen and "/second" in seen


def test_empty_frozen_baseline_and_missing_manual_proof_do_not_sign(db_session):
    vid, rid = _revision(db_session, [], frozen=True)
    check = acceptance.compute_version_readiness(db_session, project_id=1, version_id=vid)
    assert not check["can_go"] and not check["can_conditional_go"]
    assert "NO_ACTIVE_CASES" in {g["code"] for g in check["blocking_gates"]}
    with pytest.raises(APIException, match="REVISION_FROZEN"):
        store.update_eval_revision_cases(db_session, project_id=1, revision_id=rid, cases=[])
    result = AgentRuntime().evaluate_ci_quality_gate(db_session, project_id=1, pack_slug="wrong-pack", version_id=vid)
    assert not result["pass_gate"] and result["exit_code"] == 1


def test_status_is_server_owned_and_manual_fail_can_be_retested(db_session):
    case = EvalCaseItem(case_id="A", title="Verify resource", steps=["Read resource"])
    _, rid = _revision(db_session, [case])
    args = dict(project_id=1, revision_id=rid)
    incoming = {**case.model_dump(mode="json"), "status": "PASS"}
    update = store.update_eval_revision_cases(db_session, **args, cases=[incoming])
    assert update["cases"][0]["status"] == "NOT_RUN"
    verify = dict(**args, case_id="A", reviewer="QA")
    with pytest.raises(APIException, match="MANUAL_EVIDENCE_REQUIRED"):
        acceptance.manual_verify_eval_case(db_session, **verify, status="MANUAL_PASS")
    acceptance.manual_verify_eval_case(db_session, **verify, status="MANUAL_FAIL", evidence_note="Observed failure")
    defect = db_session.query(QaDefectLedger).one()
    assert defect.status == "OPEN"
    acceptance.manual_verify_eval_case(db_session, **verify, status="MANUAL_PASS", evidence_note="Replay succeeded")
    assert defect.status == "VERIFIED_FIXED"
    incoming["steps"] = ["Changed requirements"]
    update = store.update_eval_revision_cases(db_session, **args, cases=[incoming])
    assert update["cases"][0]["status"] == "STALE_NEED_RETEST"


def test_defect_fingerprints_and_encrypted_slots_are_scoped(db_session, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "secret_key", "isolated-test-key-for-v50-credentials")
    packs = []
    for project, slug in [(1, "alpha"), (2, "alpha"), (1, "beta")]:
        store.upsert_defect_ledger_entry(
            db_session, project_id=project, pack_slug=slug, fingerprint="a" * 64, title="Same case",
        )
        value = f"test-credential-{project}-{slug}"
        ref = "$" + "{SECRET:V50_TEST_TOKEN}"
        detail = service.upsert_pack(
            db_session, project, 1, slug=slug, display_name=slug,
            environments={"test": {"name": "test", "web_url": "https://app.example.test"}},
            auth_profiles={"member": {"name": "member", "kind": "http_login",
                                       "secret_ref": ref, "headers": {"Authorization": ref}}},
            secret_values={"V50_TEST_TOKEN": value},
        )
        assert value not in str(detail)
        packs.append((service.resolve_pack_for_project(db_session, project, slug), value))
    assert db_session.query(QaDefectLedger).count() == 3
    for pack, value in packs:
        profile = pack.auth_profiles["member"]
        assert not interpolate(ref, env_vars={}, runtime_vars={})
        assert value not in pack.model_dump_json()
        assert interpolate(profile.headers, env_vars={}, runtime_vars={}, ciphertexts=profile._encrypted_secrets) == {
            "Authorization": value,
        }


def test_missing_role_blocks_before_anonymous_execution(db_session):
    runner = build_react_runner(db_session, 1, run_id="v5-role")
    pack = discover_packs()["demo-webapp"]
    result = asyncio.run(runner(pack, SimpleNamespace(required_roles=["absent_role"])))
    assert result["outcome"] == "BLOCKED" and "AUTH_MISSING" in result["reason"]


def test_provider_endpoint_change_requires_fresh_secret(db_session):
    from app.services.ai_config_service import ai_config_service as providers

    row = providers.create_provider(db_session, 1, {
        "name": "test", "provider_type": "openai_compatible", "models": ["qa"],
        "default_model": "qa", "api_base_url": "https://one.invalid", "api_key": "sample",
    })
    with pytest.raises(APIException) as denied:
        providers.update_provider(db_session, 1, row.id, {"api_base_url": "https://two.invalid"})
    assert denied.value.http_status == 400
    assert row.api_base_url == "https://one.invalid"


def test_login_only_sends_credentials_to_current_environment(tmp_path):
    from app.qa_agent.runner import ArtifactRecorder, DeclarativeScenarioRunner
    from app.qa_agent.schema import AuthProfile

    pack = discover_packs()["demo-webapp"].model_copy(deep=True)
    profile = AuthProfile(name="member", kind="http_login", login_url="https://other.invalid/login",
                          payload_template={"username": "alice", "password": "sample"}, token_path="data.token",
                          token_prefix="Bearer ")
    pack.auth_profiles["member"] = profile
    requests = []

    def login(request):
        requests.append(request)
        return httpx.Response(200, json={"data": {"token": "session-sample"}})

    runner = DeclarativeScenarioRunner(http_client_factory=lambda _: httpx.Client(transport=httpx.MockTransport(login)))
    kwargs = dict(project_id=1, env_vars={"name": "test", "api_url": "https://one.invalid"},
                  runtime_vars={}, secrets=[], recorder=ArtifactRecorder("login", tmp_path), auth_sessions={})
    with pytest.raises(PermissionError):
        runner._ensure_auth(pack, "member", **kwargs)
    assert not requests
    profile.login_url = "https://one.invalid/login"
    assert runner._ensure_auth(pack, "member", **kwargs)["Authorization"] == "Bearer session-sample"
    assert len(requests) == 1 and b"alice" in requests[0].content


def test_provider_error_includes_known_code_without_echoing_body():
    from app.services.ai_client import _http_failure

    response = httpx.Response(400, json={"error": {"code": "context_length_exceeded", "message": "private prompt"}})
    message = str(_http_failure(response))
    assert "400" in message and "context_length_exceeded" in message
    assert "private prompt" not in message


def test_transport_evidence_must_match_whole_request(db_session):
    from app.qa_agent.eval_revision import RequirementPoint, _build_business_case_spec

    cases = []
    for i, (text, expected_kind) in enumerate([
        ("检查 /orders/1 接口可达性", "http_endpoint"),
        ("检查 /orders/1 的库存数量应为三件", "browser_or_manual"),
        ("首页商品库存可达三件", "browser_or_manual"),
        ("检查首页可达性", "http_reachability"),
        ("检查首页返回安全响应头", "browser_or_manual"),
    ]):
        point = RequirementPoint(point_id=str(i), text=text)
        _, _, spec = _build_business_case_spec(point, "demo-webapp")
        assert spec["verifiability"] == expected_kind
        # Previously generated suites and model plans may still claim this is transport-only.
        if i in (1, 2):
            spec["verifiability"] = "http_endpoint" if i == 1 else "http_reachability"
        cases.append(EvalCaseItem(case_id=str(i), title=text, oracle=spec))
    cases.append(EvalCaseItem(case_id="auth", title="检查 /private 可达性", oracle={
        "verifiability": "http_endpoint", "target_paths": ["/private"],
    }))
    _, rid = _revision(db_session, cases, frozen=True)

    def handle(request):
        return httpx.Response(403 if request.url.path == "/private" else 200, json={"quantity": 42})

    result = acceptance.execute_eval_revision(
        db_session, project_id=1, revision_id=rid, target_url="https://app.example.test",
        client_factory=lambda _: httpx.Client(transport=httpx.MockTransport(handle)), use_llm_root_cause=False,
    )
    assert [case["status"] for case in result["revision"]["cases"]] == [
        "PASS", "NEEDS_VERIFY", "NEEDS_VERIFY", "PASS", "NEEDS_VERIFY", "BLOCKED",
    ]
    assert not db_session.query(QaDefectLedger).count()


@pytest.mark.parametrize("reason", ["timeout", "redirect", "unregistered"])
def test_no_baseline_from_incomplete_probe(db_session, reason):
    cases = [EvalCaseItem(case_id="A", title="检查首页可达性", oracle={"verifiability": "http_reachability"})]
    _, rid = _revision(db_session, cases, frozen=True)
    paths = []

    def handle(request):
        paths.append(request.url.path)
        if reason == "timeout":
            raise httpx.ReadTimeout("No read")
        return httpx.Response(302, headers={"Location": "/target"})

    result = acceptance.execute_eval_revision(
        db_session, project_id=1, revision_id=rid, use_llm_root_cause=False,
        target_url="https://other.example.test" if reason == "unregistered" else "https://app.example.test",
        client_factory=lambda _: httpx.Client(transport=httpx.MockTransport(handle)),
    )
    assert result["revision"]["cases"][0]["status"] == "BLOCKED"
    assert not db_session.query(QaDefectLedger).count()
    assert paths == ([] if reason == "unregistered" else ["/"])
