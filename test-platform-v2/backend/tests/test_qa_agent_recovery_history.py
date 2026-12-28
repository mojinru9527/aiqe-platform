"""End-to-end persistence checks using isolated clients and temporary SQLite projects."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.core.exceptions import APIException
from app.models.qa_agent import QaAgentAccountLease
from app.qa_agent import account_pool, scheduler, service
from app.qa_agent.pack_loader import discover_packs
from app.qa_agent.risk_policy import evaluate_autonomy
from app.qa_agent.runner import DeclarativeScenarioRunner
from app.qa_agent.verification.checks import now_ms
from app.qa_agent.verification.history import summarize
from app.qa_agent.verification.news import ADMIN_QUERY, VISIBLE_LIST

PACK = "demo-webapp"
REF = "${SECRET:TEST5_ADMIN_ACCOUNT}"
PROJECT = dict(project_id=1, user_id=1, pack_slug=PACK)


def register(db, label="test", secret=REF):
    return account_pool.register_account(
        db,
        project_id=1,
        pack_slug=PACK,
        role="admin_test",
        account_label=label,
        secret_ref=secret,
    )


def test_crashed_owned_lease_remains_unavailable_on_expiry(db_session):
    register(db_session)
    with pytest.raises(APIException):
        register(db_session, "another")
    params = dict(project_id=1, pack_slug=PACK, role="admin_test", secret_ref=REF)
    lease = account_pool.acquire_lease(db_session, **params, run_id="old")
    row = db_session.get(QaAgentAccountLease, lease["id"])
    row.leased_until = datetime.now(UTC) - timedelta(seconds=2)
    db_session.flush()
    assert not account_pool.verify_fencing_token(db_session, lease_id=row.id, run_id="old", fencing_token=1)
    assert account_pool.list_accounts(db_session, 1, PACK)[0]["status"] == "QUARANTINED"
    with pytest.raises(APIException):
        account_pool.acquire_lease(db_session, **params, run_id="new")
    account_pool.unlock_account(db_session, project_id=1, lease_id=row.id, user_id=1, note="旧会话已失效")
    assert account_pool.acquire_lease(db_session, **params, run_id="new")["fencing_token"] == 2


@pytest.fixture
def news_setup(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("QA_AGENT_ARTIFACTS_DIR", str(tmp_path / "proof"))
    monkeypatch.delenv("SPORTS_ADMIN_COOKIE", raising=False)
    monkeypatch.delenv("AIQE_SECRET_SPORTS_ADMIN_COOKIE", raising=False)
    pack = discover_packs()[PACK]
    env = pack.environments["test"]
    path = tmp_path / "isolated-test-profile.json"
    path.write_text(
        json.dumps({"origin": env.admin_url, "project_id": 1, "user_code": "test-user", "sms_code": "test-code"}),
        encoding="utf8",
    )
    monkeypatch.setenv("SPORTS_QA_ADMIN_PROFILE", str(path))
    article = {
        "id": 12,
        "news_id": "n7",
        "sportType": "football",
        "nodes": ["camel"],
        "groupId": "g",
        "audit_status": 1,
        "sport_live_news_show": "1",
        "language": 0,
        "sport_live_news_title": "Heading",
    }
    state = {"verified": True, "absent": False, "calls": [], "forms": [], "pack": pack}
    calls = state["calls"]

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/login":
            return httpx.Response(200, json={"success": True}, headers={"Set-Cookie": "auth=temporary; Path=/"})
        if req.url.path == "/logout":
            assert req.headers["cookie"] == "auth=temporary"
            return httpx.Response(200, json={"success": True})
        if req.url.path == "/nav":
            assert req.headers["cookie"] == "auth=temporary"
            if state["verified"]:
                return httpx.Response(302, headers={"Location": "/login"})
            return httpx.Response(200, json={"data": ["authenticated"]})
        if req.url.path == ADMIN_QUERY:
            state["forms"].append(req.content.decode())
            assert req.headers["cookie"] in {"auth=temporary", "external=borrowed"}
        else:
            assert req.url.path == VISIBLE_LIST and "cookie" not in req.headers
            assert "/nav" in calls or state.get("external")
        return httpx.Response(
            200,
            json={
                "status": 200,
                "data": {
                    "current": 1,
                    "size": 15,
                    "total": 1,
                    "records": [article],
                },
            },
        )

    def visit(url, *, client, sports, **_):
        assert "/nav" in calls or state.get("external")
        rows = [] if state["absent"] else [{"key": "n7", "title": "Heading"}]
        return {
            "views": [
                {
                    "sport": sports[0],
                    "phase": "initial",
                    "url": url,
                    "client": client,
                    "links": rows,
                    "empty": not rows,
                    "locale": "en",
                    "observed_ms": now_ms(),
                }
            ]
        }

    runner = DeclarativeScenarioRunner(
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(handler), timeout=t),
        news_visitor=visit,
        artifacts_root=tmp_path / "proof",
    )

    def launch(**targets):
        return service.launch_suite_run(
            db_session,
            **PROJECT,
            suite_id="cross-end-sync",
            extra_vars={"sports": ["football"], **targets},
            runner=runner,
        )

    return state, launch, runner


def test_owned_admin_signs_out_before_browser_and_retest_is_pinned(db_session, news_setup):
    register(db_session)
    state, launch, runner = news_setup
    state["absent"] = True
    first = launch()
    assert first["outcome"] == "FAIL", first
    assert state["calls"] == ["/login", "/login", ADMIN_QUERY, "/logout", "/nav", VISIBLE_LIST]
    assert first["summary"]["auth_cleanup"][0]["logout_verified"] is True
    assert first["summary"]["targets"]["news_id"] == "n7"
    assert {i["state"] for i in first["summary"]["issue_history"]} == {"new"}
    assert "news_id=" not in state["forms"][0]
    state["absent"] = False
    retest = service.retest_failed_cases(
        db_session,
        project_id=1,
        user_id=1,
        run_id=first["id"],
        runner=runner,
    )
    assert "news_id=n7" in state["forms"][1]
    assert retest["round_diff"]["fixed_cases"] == ["NEWS"]
    ids = [first["id"], retest["run"]["id"]]
    assert {r["id"] for r in service.list_runs(db_session, 1, run_ids=ids)} == set(ids)
    assert service.list_runs(db_session, 2, run_ids=ids) == []
    assert [r["id"] for r in service.list_runs(db_session, 1, run_ids=ids[:1])] == ids[:1]
    assert {i["state"] for i in retest["run"]["summary"]["issue_history"]} == {"recovered"}
    report = service.export_run_markdown(db_session, 1, first["id"])["markdown"]
    assert all(t in report for t in ("模拟回放", "球类相符", "已勾选", "回归变化", "n7", "H5"))
    assert not any(t in report for t in ("test-code", "auth=temporary"))
    art = next(a for a in first["artifacts"] if a["kind"] == "business_observations")
    file, _ = service.get_run_artifact(db_session, 1, first["id"], art["id"])
    Path(file).write_text("tampered", encoding="utf8")
    audited = service.get_run(db_session, 1, first["id"])
    assert audited["outcome"] == "BLOCKED"
    listed = next(r for r in service.list_runs(db_session, 1) if r["id"] == first["id"])
    assert listed["outcome"] == listed["summary"]["goals"][0]["outcome"] == "BLOCKED"
    assert listed["summary"]["issue_history"] == []
    assert audited["cases"][0]["error_code"] == "UNVERIFIED_ARTIFACT"
    assert "本轮证据" in service.export_run_markdown(db_session, 1, first["id"])["markdown"]
    with pytest.raises(APIException):
        service.get_run_artifact(db_session, 1, first["id"], art["id"])


def test_logout_http_ok_with_still_active_session_is_not_success(db_session, news_setup):
    register(db_session)
    state, launch, _ = news_setup
    state["verified"] = False
    run = launch()
    assert run["outcome"] == "BLOCKED"
    assert run["blocked_cases"] == 1
    assert run["cases"][-1]["error_code"] == "CLEANUP_UNVERIFIED"
    assert run["summary"]["account_leases_released"][0]["status"] == "QUARANTINED"


def test_external_cookie_is_not_account_we_can_log_out(db_session, monkeypatch, news_setup):
    state, launch, _ = news_setup
    state["external"] = True
    monkeypatch.setenv("SPORTS_ADMIN_COOKIE", "external=borrowed")
    register(db_session, secret=state["pack"].auth_profiles["admin_test"].secret_ref)
    run = launch()
    assert run["outcome"] == "PASS", run["cases"]
    assert state["calls"] == [ADMIN_QUERY, VISIBLE_LIST]
    assert run["summary"]["auth_cleanup"] == [
        {"profile": "admin_test", "ownership": "external", "logout_verified": None},
    ]
    assert run["summary"]["account_leases_released"][0]["status"] == "FREE"
    assert run["summary"]["account_leases_released"][0]["last_logout_verified"] is False


def test_unbound_slot_does_not_open_other_session(db_session, news_setup):
    state, launch, _ = news_setup
    register(db_session, secret="unrelated")
    with pytest.raises(APIException):
        launch()
    assert not state["calls"]


def matrix(broken: bool, *, reachable: bool = True):
    rows = [
        {
            "site_key": site,
            "locale": locale,
            "node": "shared",
            "http_status": 200 if reachable else 0,
            "undefined_iframe": broken,
            "rtl_ok": True,
            "status": "FAIL" if broken or not reachable else "PASS",
        }
        for site in ("g3_tv", "camel_is")
        for locale in ("en", "ar")
    ]
    return [{"case_id": "matrix", "kind": "matrix_patrol", "detail": {"rows": rows}}]


def test_56_repeat_failures_group_into_four_independent_issues():
    ledger = {}
    for i in range(14):
        changes, ledger = summarize(str(i), matrix(True), ledger)
        assert len(changes) == 4
        assert all(i2["state"] == ("new" if i == 0 else "ongoing") for i2 in changes)
        assert all(i2["occurrences"] == i + 1 for i2 in changes)
    changes, ledger = summarize("missing", [], ledger)
    assert [c["state"] for c in changes] == ["unverified"] * 4
    changes, ledger = summarize("outage", matrix(False, reachable=False), ledger)
    assert {c["state"] for c in changes} == {"unverified", "new"}
    changes, ledger = summarize("restored", matrix(False), ledger)
    assert {c["state"] for c in changes} == {"recovered"}
    changes, ledger = summarize("again", matrix(True), ledger)
    assert len(changes) == 4 and all(c["state"] == "reopened" and c["occurrences"] == 15 for c in changes)


def test_schedule_only_coalesces_identical_delivered_alerts(db_session, monkeypatch, tmp_path):
    service.update_pack_integrations(
        db_session,
        **PROJECT,
        notifications={"enabled": True, "channel": "webhook"},
    )
    scheduled = scheduler.create_schedule(db_session, **PROJECT, suite_id="multi-site-i18n", name="测试")
    sent = []
    health = {"broken": True}

    def send(*args, **kwargs):
        sent.append(kwargs["run"]["id"])
        return {"sent": len(sent) > 1}

    def read(request):
        if health["broken"] and request.headers["node"] == "camel" and request.headers["accept-language"] == "en":
            return httpx.Response(503)
        return httpx.Response(200, text='<html dir="rtl">visible</html>')

    monkeypatch.setattr(scheduler, "notify_run_result", send)
    runner = DeclarativeScenarioRunner(
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(read)),
        artifacts_root=tmp_path,
    )

    def tick():
        return scheduler.trigger_schedule(
            db_session,
            project_id=1,
            user_id=1,
            schedule_id=scheduled["id"],
            runner=runner,
        )

    assert tick()["notification"]["sent"] is False
    assert tick()["notification"]["sent"] is True
    assert tick()["notification"]["skipped"] is True
    health["broken"] = False
    assert tick()["run"]["outcome"] == "PASS"
    health["broken"] = True
    assert tick()["notification"]["sent"] is True
    assert len(sent) == 4


def test_preview_confirmation_is_bound_to_actor_sport_and_site(db_session, news_setup):
    from app.api.v1.qa_agent_ai import NlDispatchIn

    state, _, runner = news_setup
    prompt = "核实主站足球资讯 news_id=n7"
    plan = service.nl_dispatch(db_session, **PROJECT, instruction=prompt)["plan"]
    assert plan["targets"] == {"sports": ["football"], "sites": ["g3_tv"], "news_id": "n7"}
    for changed in (prompt.replace("足球", "篮球"), prompt.replace("主站", "bball1"), prompt + " H5"):
        request = NlDispatchIn(
            pack_slug=PACK, instruction=changed, plan_digest=plan["plan_digest"], execute=True, human_confirmed=True
        )
        with pytest.raises(APIException, match="PLAN_CHANGED"):
            service.nl_dispatch(db_session, project_id=1, user_id=1, runner=runner, **request.model_dump())
    write = "l1-test5-live-write-rollback"
    preview = service.nl_dispatch(db_session, **PROJECT, instruction=write, execute=True)
    assert preview["requires_confirm"] and not preview["runs"]
    options = dict(instruction=write, execute=True, human_confirmed=True, runner=runner)
    with pytest.raises(APIException, match="PLAN_REQUIRED"):
        service.nl_dispatch(db_session, **PROJECT, **options)
    with pytest.raises(APIException, match="PLAN_CHANGED"):
        service.nl_dispatch(
            db_session, **{**PROJECT, "user_id": 2}, **options, plan_digest=preview["plan"]["plan_digest"]
        )
    assert not state["calls"]


def test_approval_does_not_cover_a_changed_target_or_compensation(tmp_path):
    pack = discover_packs()[PACK]
    suite = pack.suites["l1-favorites-cycle"].model_copy(deep=True)
    policy = evaluate_autonomy(pack, suite)
    calls = []
    runner = DeclarativeScenarioRunner(
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(lambda r: calls.append(r))),
        artifacts_root=tmp_path,
    )
    args = dict(run_id="old-approval", approved_hash=policy.template_hash)
    changed = {"target_match_id": "another"}
    assert runner.run_suite(pack, suite, **args, extra_vars=changed).outcome == "BLOCKED"
    suite.teardown_steps[0].json_body["extra"] = "changed"
    assert runner.run_suite(pack, suite, **args).outcome == "BLOCKED"
    assert not calls


@pytest.mark.parametrize("case", ["preexisting", "ineffective", "cancel"])
def test_compensation_uses_original_snapshot_even_if_interrupted(tmp_path, monkeypatch, case):
    monkeypatch.setenv("SPORTS_API_AUTH", "Bearer mock-user-token")
    pack = discover_packs()[PACK]
    suite = pack.suites["l1-favorites-cycle"]
    key = suite.variables["target_match_id"]
    favorites = {"untouched"}
    if case == "preexisting":
        favorites.add(key)
    writes = []

    def handler(req):
        action = req.url.path.rsplit("/", 1)[-1]
        if action == "login":
            return httpx.Response(200, json={"code": 0, "data": {"token": "mock-jwt"}})
        if action == "logout":
            return httpx.Response(200, json={"code": 0})
        if action == "userInfo":
            return httpx.Response(401)
        if action == "list":
            return httpx.Response(200, json={"code": 0, "data": sorted(favorites)})
        assert action in {"add", "cancel"}
        writes.append(action)
        if action == "add":
            favorites.add(key)
        elif case != "ineffective":
            favorites.discard(key)
        return httpx.Response(200, json={"code": 0, "data": {"id": "fav-101"}})

    runner = DeclarativeScenarioRunner(
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(handler)), artifacts_root=tmp_path
    )
    result = runner.run_suite(
        pack,
        suite,
        run_id=f"restore-{case}",
        approved_hash=evaluate_autonomy(pack, suite).template_hash,
        is_cancelled=lambda: case == "cancel" and bool(writes),
    )
    assert result.outcome != "PASS"
    assert "untouched" in favorites
    if case == "preexisting":
        assert not writes and key in favorites
    elif case == "ineffective":
        assert writes == ["add", "cancel"] and key in favorites
        assert not result.summary["teardown_verified"] and result.cases[-1]["case_id"] == "CLEANUP"
    else:
        assert result.outcome == "CANCELED"
        assert writes == ["add", "cancel"] and key not in favorites
        assert result.summary["teardown_verified"]


def test_console_http_contract_prevents_stale_preview_and_unscoped_polling(client, auth_headers, db_session):
    from app.models.qa_agent import QaAgentRun

    dispatch = "/api/v1/qa-agent/nl-dispatch"
    runs = "/api/v1/qa-agent/runs"
    instruction = "检查资讯 " + "主站 " * 180 + "球类=篮球 news_id=b-23 PC H5"
    preview = client.post(dispatch, headers=auth_headers, json={"pack_slug": PACK, "instruction": instruction})
    assert preview.status_code == 200
    plan = preview.json()["data"]["plan"]
    assert plan["targets"]["sports"] == ["篮球"]
    assert len(plan["plan_digest"]) == 64
    changed = dict(
        pack_slug=PACK,
        instruction=instruction.replace("篮球", "足球"),
        execute=True,
        human_confirmed=True,
        plan_digest=plan["plan_digest"],
    )
    assert client.post(dispatch, headers=auth_headers, json=changed).status_code == 409
    assert client.post(dispatch, headers=auth_headers, json={**changed, "plan_digest": "bad"}).status_code == 422
    assert client.post(dispatch, headers=auth_headers, json={**changed, "instruction": "稿" * 1601}).status_code == 422
    assert db_session.query(QaAgentRun).count() == 0
    assert client.get(runs, headers=auth_headers, params={"run_ids": "only-one,other"}).json()["data"] == []
    assert client.get(runs, headers=auth_headers, params={"run_ids": ""}).status_code == 422
    assert client.get(runs, headers=auth_headers, params={"run_ids": ",".join(["id"] * 101)}).status_code == 422
    available = client.get("/api/v1/qa-agent/packs", headers=auth_headers).json()["data"]
    suites = next(pack for pack in available if pack["slug"] == PACK)["suites"]
    template = next(s for s in suites if s["suite_id"] == "l1-test5-live-write-rollback")
    confirmation = dict(pack_slug=PACK, suite_id=template["suite_id"], human_confirmed=True)
    for extra in (
        {},
        {"template_hash": "0" * 64},
        {"template_hash": template["template_hash"], "extra_vars": {"id": "x"}},
    ):
        assert client.post(runs, headers=auth_headers, json={**confirmation, **extra}).status_code == 409
    assert db_session.query(QaAgentRun).count() == 0


@pytest.mark.parametrize("background", [False, True], ids=["sync", "async"])
def test_interrupted_execution_durably_quarantines_and_records_failure(
    db_session,
    news_setup,
    monkeypatch,
    background,
):
    from types import SimpleNamespace

    from sqlalchemy.orm import sessionmaker

    lease = register(db_session)
    _, _, runner = news_setup
    sessions = sessionmaker(bind=db_session.get_bind())
    pending = []
    monkeypatch.setattr(service, "SessionLocal", sessions)
    monkeypatch.setattr(
        service,
        "threading",
        SimpleNamespace(Thread=lambda **kw: SimpleNamespace(start=lambda: pending.append(kw["target"]))),
    )

    def interrupt(*_args, **kwargs):
        with sessions() as other:
            slot = other.get(QaAgentAccountLease, lease["id"])
            assert slot.status == "LEASED" and slot.holder_run_id == kwargs["run_id"]
        raise RuntimeError("confidential login material")

    monkeypatch.setattr(runner, "run_suite", interrupt)
    run = service.launch_suite_run(
        db_session,
        **PROJECT,
        suite_id="cross-end-sync",
        runner=runner,
        async_mode=background,
        extra_vars={"news_id": "n7", "password": "confidential"},
    )
    if background:
        assert run["status"] == "RUNNING"
        pending.pop()()
    db_session.rollback()
    saved = service.get_run(db_session, 1, run["id"])
    assert saved["status"] == "FAILED" and saved["outcome"] == "BLOCKED"
    assert saved["summary"]["worker_error"] == "RuntimeError"
    assert saved["summary"]["targets"] == {"news_id": "n7"}
    assert saved["blocked_cases"] == saved["total_cases"] == 2
    assert [c["case_id"] for c in saved["cases"]] == ["EXECUTION", "CLEANUP"]
    assert "confidential" not in json.dumps(saved)
    assert account_pool.list_accounts(db_session, 1, PACK)[0]["status"] == "QUARANTINED"


def test_expired_slot_after_proven_logout_has_one_clear_block_and_a_verifiable_retest(
    db_session,
    news_setup,
    monkeypatch,
):
    lease = register(db_session)
    _, launch, runner = news_setup
    release = account_pool.release_lease

    def expired(db, **kwargs):
        row = db.get(QaAgentAccountLease, kwargs["lease_id"])
        row.leased_until = datetime.now(UTC) - timedelta(seconds=2)
        db.flush()
        return release(db, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(account_pool, "release_lease", expired)
        run = launch()
    assert run["summary"]["auth_cleanup"][0]["logout_verified"] is True
    assert run["outcome"] == "BLOCKED" and run["blocked_cases"] == 1
    assert run["total_cases"] == run["passed_cases"] + 1 == len(run["cases"])
    assert run["cases"][-1]["case_id"] == "CLEANUP" and "租约" in run["cases"][-1]["reasons"][0]
    account_pool.unlock_account(db_session, project_id=1, lease_id=lease["id"], user_id=1, note="模拟会话已退出")
    retest = service.retest_failed_cases(db_session, project_id=1, user_id=1, run_id=run["id"], runner=runner)
    assert retest["run"]["outcome"] == "PASS"
    assert retest["round_diff"]["fixed_cases"] == ["CLEANUP"]
    assert not retest["round_diff"]["still_failing"]


def test_schedule_confirmation_binds_boundary_templates_and_mock_status(db_session, monkeypatch):
    from app.api.v1.qa_agent_ops import ScheduleCreateIn

    pack = discover_packs()[PACK].model_copy(deep=True)
    monkeypatch.setattr(service, "_load_effective_pack", lambda *args, **kwargs: (pack, None))
    for sid in ("chat-recall-reconnect", "halftime-ad-recovery", "l1-favorites-cycle"):
        with pytest.raises(APIException, match="无法直接定时巡检"):
            scheduler.create_schedule(db_session, **PROJECT, suite_id=sid, name="无参数")
    suite = pack.suites["l1-test5-live-write-rollback"]
    decision = evaluate_autonomy(pack, suite)
    request = ScheduleCreateIn(
        pack_slug=PACK, suite_id=suite.suite_id, human_confirmed=True, template_hash=decision.template_hash
    )
    for digest in (None, "0" * 64):
        with pytest.raises(APIException, match="TEMPLATE_CHANGED"):
            scheduler.create_schedule(
                db_session, project_id=1, user_id=1, **{**request.model_dump(), "template_hash": digest}
            )
    created = scheduler.create_schedule(db_session, project_id=1, user_id=1, **request.model_dump())
    assert created["approved_template_hash"] == decision.template_hash
    pack.target_boundary.default_headers.update({"node": "bball1"})
    with pytest.raises(APIException, match="重新审批"):
        scheduler.trigger_schedule(db_session, project_id=1, user_id=1, schedule_id=created["id"])
    assert scheduler.list_schedules(db_session, 1)[0]["total_runs"] == 0


def test_successful_mock_run_does_not_authorize_live_writes(db_session, monkeypatch):
    from app.models.qa_agent import QaAgentRun

    pack = discover_packs()[PACK]
    suite = pack.suites["l1-test5-live-write-rollback"]
    decision = evaluate_autonomy(pack, suite)
    db_session.add(
        QaAgentRun(
            project_id=1,
            created_by=1,
            pack_slug=PACK,
            suite_id=suite.suite_id,
            environment=suite.environment,
            approval_status="APPROVED",
            outcome="PASS",
            status="COMPLETED",
            summary_json={
                "template_hash": decision.template_hash,
                "teardown_verified": True,
                "evidence_mode": "replay",
            },
        )
    )
    db_session.flush()
    monkeypatch.setattr(DeclarativeScenarioRunner, "run_suite", lambda *args, **kwargs: pytest.fail("Must not execute"))
    result = service.launch_suite_run(db_session, **PROJECT, suite_id=suite.suite_id)
    assert result["status"] == "PENDING_CONFIRM"
