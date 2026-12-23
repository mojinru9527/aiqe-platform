"""VNext.1: regressions for the assessment against 9f2a279, with no external traffic."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Thread

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models.eval_set import EvalItem, EvalSet, EvalWaiver, KnowledgePatch
from app.models.qa_agent import QaAgentRun
from app.qa_agent import mobile_devices, service
from app.services.eval import eval_generator as gen
from app.services.eval import eval_service as ev
from tests.eval_proof import proof


def sample(db, mode="react_agent", *, priority="P0", **kwargs):
    es = EvalSet(project_id=1, title="足球栏目", pack_slug="demo-webapp", quality_score=95)
    db.add(es)
    db.flush()
    item = EvalItem(
        eval_set_id=es.id,
        title="首屏不应出现篮球稿",
        priority=priority,
        is_hard_gate=priority == "P0",
        execution_mode=mode,
        **kwargs,
    )
    db.add(item)
    db.flush()
    return es, item


def dispatch(db, es, **kwargs):
    return ev.approve_and_dispatch_eval_set(db, 1, es.id, user_id=1, **kwargs)


def run(db, rid, project=1, status="COMPLETED"):
    row = QaAgentRun(
        id=rid,
        project_id=project,
        pack_slug="demo-webapp",
        suite_id="react-agent",
        mode="react_agent",
        environment="test",
        status=status,
        outcome="PASS",
        total_cases=1,
        passed_cases=1,
        created_by=1,
        cases_json=[
            {
                "outcome": "PASS",
                "detail": {
                    "action": "inspect_live_page",
                    "observation": {"http_status": 200, "console_error_count": 0, "mobile_checks":{"horizontal_overflow":False}},
                },
            }
        ],
    )
    db.add(row)
    db.flush()
    return {"id": rid, "outcome": "PASS"}


def test_full_coverage_and_compound_requirements(db_session):
    req = "\n".join(f"{i}. 第{i}行独立检查" for i in range(1, 21))
    assert len(gen.extract_atomic_acs(req)) == 20
    assert len(gen.extract_atomic_acs("主页无篮球稿；切回足球；未勾选必须隐藏。")) == 3
    assert gen.extract_atomic_acs("版本 1.2.3 " + "用例" * 180 + "末尾")[0]["text"].endswith("末尾")
    es = gen.generate_eval_set(
        db_session,
        project_id=1,
        user_id=1,
        pack_slug="demo-webapp",
        requirement_text=req,
        use_ai=False,
        scope_profile="full",
    )
    data = ev.get_eval_set_detail(db_session, 1, es.id)
    assert not data["quality_breakdown"]["missing_ac_ids"]
    assert len({it["source_trace"]["ac_ref"] for it in data["items"]}) == 20


def test_quality_and_precondition_gate(db_session):
    es, item = sample(db_session)
    es.quality_score = 15
    with pytest.raises(ValueError, match="80"):
        dispatch(db_session, es, dry_run_dispatch=True)
    es.quality_score = 95
    item.preconditions = "游客"
    digest = dispatch(db_session, es, dry_run_dispatch=True)["eval_set_hash"]
    item.preconditions = "会员"
    assert ev._compute_eval_set_hash(es, [item]) != digest
    with pytest.raises(ValueError):
        dispatch(db_session, es)


@pytest.mark.parametrize("fault", ["launch", "missing", "other_project", "queued"])
def test_every_target_must_report(db_session, monkeypatch, fault):
    es, item = sample(
        db_session,
        oracle_json='{"checks":["no_console_errors","horizontal_overflow == false"]}',
        target_clients_json='["desktop_chromium","android:demo"]',
    )
    calls = []

    def launch(db, **kw):
        calls.append(kw["client_target"])
        if len(calls) == 1:
            return run(db, "desktop")
        if fault == "launch":
            raise RuntimeError("device unavailable")
        if fault == "missing":
            return {"id": "gone"}
        return run(db, "phone", project=2 if fault == "other_project" else 1, status="QUEUED")

    monkeypatch.setattr(service, "launch_agent_task", launch)
    dispatch(db_session, es, client_targets=["desktop_chromium"])
    dispatch(db_session, es, client_targets=["desktop_chromium"])
    assert calls == ["desktop_chromium", "android:demo"]
    for _ in range(2):
        data = ev.sync_eval_set_runs(db_session, 1, es.id)
        assert data["release_verdict"] == ("PENDING" if fault == "queued" else "BLOCKED")
        assert len(data["items"][0]["execution_summary"]["records"]) == 2


@pytest.mark.parametrize(
    ("obs", "expect"),
    [
        ({"console_errors": ["error"]}, "FAIL"),
        ({"mobile_checks": {"broken_image_count": 2}}, "FAIL"),
        ({"http_status": 0}, "BLOCKED"),
        ({"mobile_checks": {}}, "BLOCKED"),
        ({}, "PASS"),
    ],
)
def test_probe_checks_real_observations(db_session, monkeypatch, obs, expect):
    es, item = sample(
        db_session,
        "mobile_probe",
        executable_spec_json='{"url":"https://example.invalid/"}',
        oracle_json='{"checks":["no_console_errors","broken_images == 0","horizontal_overflow == false"]}',
    )
    monkeypatch.setattr(
        mobile_devices,
        "visit_browser_on_client",
        lambda *a, **k: {
            "http_status": 200,
            "console_errors": [],
            "failed_requests": [],
            "mobile_checks": {"broken_image_count": 0, "horizontal_overflow": False},
            **obs,
        },
    )
    data = dispatch(db_session, es)
    assert data["items"][0]["execution_outcome"] == expect
    assert data["items"][0]["execution_summary"]["records"][0]["assertions"]


def test_health_only_not_business_pass(db_session, monkeypatch):
    es, _ = sample(
        db_session,
        "mobile_probe",
        executable_spec_json='{"url":"https://example.invalid/"}',
        target_clients_json='["android:demo"]',
    )
    monkeypatch.setattr(mobile_devices, "probe_device", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(mobile_devices, "visit_browser_on_client", lambda *a, **k: {"http_status": 200})
    assert dispatch(db_session, es)["release_verdict"] == "BLOCKED"


@pytest.mark.parametrize("asynchronous", [True, False])
def test_declared_check_must_be_forwarded_and_verified(db_session, monkeypatch, asynchronous):
    es, item = sample(db_session, oracle_json='{"checks":["no_basketball_in_football"]}')

    def launch(db, **kw):
        assert "no_basketball_in_football" in kw["instruction"]
        return run(db, "unknown")

    monkeypatch.setattr(service, "launch_agent_task", launch)
    data = dispatch(db_session, es, async_mode=asynchronous)
    assert item.latest_run_id == "unknown"
    if asynchronous:
        data = ev.sync_eval_set_runs(db_session, 1, es.id)
    assert data["release_verdict"] == "BLOCKED"


def test_api_protects_automatic_and_hard_gate(client, auth_headers, db_session):
    es, it = sample(db_session, execution_outcome="FAIL")
    es.status = "completed"
    db_session.commit()
    path = f"/api/v1/eval-sets/{es.id}/items/{it.id}"
    assert client.post(path + "/outcome", headers=auth_headers, json={"outcome": "PASS"}).status_code == 422
    response = client.post(
        path + "/waive", headers=auth_headers, json={"waiver_type": "update_spec", "business_reason": "待澄清"}
    )
    data = response.json()["data"]
    assert data["release_verdict"] == "NO_GO"
    assert data["items"][0]["execution_outcome"] == "FAIL"
    assert data["knowledge_patches"][0]["status"] == "pending"
    assert not any(w["status"] == "active" for w in data["waivers"])


def test_api_manual_history(client, auth_headers, db_session):
    es, it = sample(db_session, "manual_only", priority="P1")
    db_session.commit()
    path = f"/api/v1/eval-sets/{es.id}/items/{it.id}/outcome"

    def post(outcome, **summary):
        return client.post(path, headers=auth_headers, json={"outcome": outcome, "summary": summary})

    assert post("PASS", note="提前录入").status_code == 422
    dispatch(db_session, es)
    db_session.commit()
    assert post("PASS", note="  ").status_code == 422
    assert post("FAIL", note="实际出现篮球稿", user_id=999, run_ids=["forged"]).status_code == 200
    data = post("PASS", note="复测已隐藏", **proof("after")).json()["data"]
    summary = data["items"][0]["execution_summary"]
    assert [h["outcome"] for h in summary["history"]] == ["FAIL", "PASS"]
    assert all(h["user_id"] != 999 and h["recorded_at"] for h in summary["history"])
    assert "run_ids" not in summary


@pytest.mark.parametrize("list_first", [True, False])
def test_expired_on_read(db_session, list_first):
    es, it = sample(db_session, "manual_only", priority="P1")
    dispatch(db_session, es)
    ev.record_item_outcome(db_session, 1, es.id, it.id, user_id=1, outcome="FAIL", summary={"note":"出现篮球稿"})
    data = ev.waive_eval_item(db_session, 1, es.id, it.id, user_id=1, business_reason="接受", approver_name="PM")
    assert data["release_verdict"] == "CONDITIONAL_GO"
    db_session.get(EvalWaiver, data["waivers"][0]["id"]).expires_at = datetime.now(UTC) - timedelta(hours=1)
    db_session.flush()
    if list_first:
        assert ev.list_eval_sets(db_session, 1)[0]["release_verdict"] == "NO_GO"
    assert ev.get_eval_set_detail(db_session, 1, es.id)["release_verdict"] == "NO_GO"
    assert ev.list_eval_sets(db_session, 1)[0]["release_verdict"] == "NO_GO"


def test_all_devices_with_verified_data_pass_then_unavailable_blocks(db_session, monkeypatch):
    es, item = sample(
        db_session,
        oracle_json='{"checks":["no_console_errors","horizontal_overflow == false"]}',
        target_clients_json='["desktop_chromium","android:demo"]',
    )

    def launch(db, **kw):
        device = kw["client_target"]
        result = run(db, device)
        if device == "android:demo":
            row = db.get(QaAgentRun, device)
            cases = json.loads(json.dumps(row.cases_json))
            cases[0]["detail"]["observation"]["client_evidence"] = {"device_id": device, "real_device": True}
            row.cases_json = cases
        return result

    monkeypatch.setattr(service, "launch_agent_task", launch)
    data = dispatch(db_session, es, async_mode=False)
    assert data["release_verdict"] == "GO"
    assert not dispatch(db_session, es)["dispatched_runs"]
    for _ in range(2):
        assert ev.sync_eval_set_runs(db_session, 1, es.id)["release_verdict"] == "GO"
    db_session.delete(db_session.get(QaAgentRun, "android:demo"))
    for _ in range(2):
        data = ev.sync_eval_set_runs(db_session, 1, es.id)
        assert data["release_verdict"] == "BLOCKED"
        assert data["items"][0]["execution_summary"]["run_ids"] == ["desktop_chromium", "android:demo"]


def test_retest_and_spec_approval_leave_original_failure(db_session, client, auth_headers, monkeypatch):
    es, item = sample(db_session, execution_outcome="FAIL")
    es.status = "completed"
    data = ev.waive_eval_item(
        db_session,
        1,
        es.id,
        item.id,
        user_id=1,
        waiver_type="update_spec",
        business_reason="新版规则",
        updated_oracle_text="足球页必须只展示足球资讯",
    )
    patch_id = data["knowledge_patches"][0]["id"]
    monkeypatch.setattr(ev.business_kb_service, "upsert_business_card", lambda *args, **kwargs: {})
    result = ev.apply_knowledge_patch(db_session, 1, patch_id, user_id=1)
    revised = ev.get_eval_set_detail(db_session, 1, result["retest_eval_set_id"])
    assert revised["source_refs"]["parent_eval_set_id"] == es.id
    assert revised["items"][0]["oracle"]["expected"] == "足球页必须只展示足球资讯"
    assert revised["items"][0]["execution_mode"] == "manual_only"
    assert revised["items"][0]["execution_outcome"] == "NOT_RUN"
    assert revised["status"] == "in_review" and revised["release_verdict"] == "PENDING"
    db_session.commit()
    draft = client.post(f"/api/v1/eval-sets/{es.id}/retest", headers=auth_headers).json()["data"]
    assert draft["id"] != revised["id"] and not draft["eval_set_hash"]
    assert not draft["items"][0]["execution_summary"] and not draft["waivers"]
    assert ev.get_eval_set_detail(db_session, 1, es.id)["release_verdict"] == "NO_GO"


def test_missing_ac_and_stale_verdict(db_session):
    es, item = sample(db_session)
    es.quality_breakdown_json = '{"missing_ac_ids":["AC-17"]}'
    with pytest.raises(ValueError):
        dispatch(db_session, es)
    es.status, es.release_verdict, item.execution_outcome = "completed", "GO", "PASS"
    db_session.flush()
    assert ev.list_eval_sets(db_session, 1)[0]["release_verdict"] == "BLOCKED"
    assert ev.get_eval_set_detail(db_session, 1, es.id)["release_verdict"] == "BLOCKED"


def test_concurrent_dispatch_and_restart_are_idempotent(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'concurrency.db'}")
    for model in (EvalSet, EvalItem, EvalWaiver, KnowledgePatch):
        model.__table__.create(engine)
    with Session(engine) as db:
        es, _ = sample(db)
        key = es.id
        db.commit()
    gate = Barrier(2)
    launched = []

    def launch(db, **kwargs):
        launched.append(kwargs["client_target"])
        db.commit()  # Same boundary as the asynchronous launcher.
        return {"id": "single-run"}

    def approve(_):
        with Session(engine) as db:
            row = db.get(EvalSet, key)
            gate.wait(timeout=10)
            result = dispatch(db, row)
            db.commit()
            return len(result["dispatched_runs"])

    monkeypatch.setattr(service, "launch_agent_task", launch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(approve, range(2))) == [0, 1]
    with Session(engine) as db:
        assert dispatch(db, db.get(EvalSet, key))["dispatched_runs"] == []
    assert launched == ["desktop_chromium"]
    engine.dispose()


def test_synthetic_device_status_and_replay_cannot_pass(db_session, monkeypatch):
    es, _ = sample(
        db_session,
        "mobile_probe",
        executable_spec_json='{"url":"https://example.invalid/"}',
        oracle_json='{"checks":["no_console_errors"]}',
    )
    monkeypatch.setattr(
        mobile_devices,
        "visit_browser_on_client",
        lambda *a, **k: {"http_status": 200, "http_observed": False, "console_errors": [], "failed_requests": []},
    )
    assert dispatch(db_session, es)["release_verdict"] == "BLOCKED"
    es2, _ = sample(db_session, oracle_json='{"checks":["no_console_errors"]}')

    def launch(db, **kw):
        res = run(db, "replay")
        db.get(QaAgentRun, "replay").summary_json = {"evidence_mode": "replay"}
        return res

    monkeypatch.setattr(service, "launch_agent_task", launch)
    assert dispatch(db_session, es2, async_mode=False)["release_verdict"] == "BLOCKED"


def test_manual_and_waiver_guards(db_session):
    es, item = sample(db_session, "manual_only", priority="P1")
    dispatch(db_session, es)
    args = (db_session, 1, es.id, item.id)
    assert es.release_verdict == "PENDING"
    with pytest.raises(ValueError):
        ev.record_item_outcome(*args, user_id=1, summary={"note": "伪造"}, run_id="bad", outcome="PASS")
    ev.record_item_outcome(*args, user_id=1, summary={"note": "无设备"}, outcome="BLOCKED")
    with pytest.raises(ValueError):
        ev.waive_eval_item(*args, user_id=1, business_reason="接受", approver_name="PM")
    ev.record_item_outcome(*args, user_id=1, summary={"note": "出现篮球"}, outcome="FAIL")
    ev.waive_eval_item(*args, user_id=1, business_reason="接受", approver_name="PM")
    waiver = db_session.query(EvalWaiver).one()
    waiver.expires_at = datetime.now(UTC) - timedelta(days=2)
    db_session.flush()
    assert ev.get_eval_set_detail(db_session, 1, es.id)["release_verdict"] == "NO_GO"
    passed = ev.record_item_outcome(*args, user_id=1, summary={"note": "复测确认仅足球", **proof("expired")}, outcome="PASS")
    assert passed["release_verdict"] == "GO" and waiver.status == "expired"


@pytest.mark.parametrize("failure,expected", [(True, "NO_GO"), (False, "BLOCKED")])
def test_legacy_run_lists_do_not_discard_unmatched_or_failed_runs(db_session, failure, expected):
    es, _ = sample(db_session, execution_summary_json='{"run_ids":["one","two"]}')
    run(db_session, "one")
    if failure:
        run(db_session, "two")
        db_session.get(QaAgentRun, "two").outcome = "FAIL"
    for _ in range(2):
        detail = ev.sync_eval_set_runs(db_session, 1, es.id)
        assert detail["release_verdict"] == expected
        assert detail["items"][0]["execution_summary"]["run_ids"] == ["one", "two"]


def test_explicit_limit_instead_of_silent_truncation():
    with pytest.raises(ValueError, match="300"):
        gen.extract_atomic_acs("检查；" * 301)


def test_connectivity_alone_cannot_prove_business_outcome(db_session, monkeypatch):
    es, _ = sample(db_session, oracle_json='{"expected":"比分一致","checks":["HTTP 200"]}')
    monkeypatch.setattr(service, "launch_agent_task", lambda db, **kw: run(db, "only-http"))
    detail = dispatch(db_session, es, async_mode=False)
    assert detail["release_verdict"] == "BLOCKED"
    checks = detail["items"][0]["execution_summary"]["records"][0]["assertions"]
    assert [check["status"] for check in checks] == ["PASS", "BLOCKED"]


def test_chromium_real_page_bad_layout_and_console_fail_despite_http_200(db_session):
    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            content = b"<!doctype html><title>fixture</title><main>football</main>"
            if self.path == "/bad":
                content += b'<div style="width:5000px">overflow</div><script>console.error("bad fixture")</script>'
            self.wfile.write(content)

    with ThreadingHTTPServer(("127.0.0.1", 0), Page) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            for path, expected in [("/good", "GO"), ("/bad", "NO_GO")]:
                es, _ = sample(
                    db_session,
                    "mobile_probe",
                    executable_spec_json=json.dumps({"url": f"http://127.0.0.1:{server.server_port}{path}"}),
                    oracle_json='{"checks":["no_console_errors","horizontal_overflow == false","broken_images == 0"]}',
                )
                result = dispatch(db_session, es)
                record = result["items"][0]["execution_summary"]["records"][0]
                assert result["release_verdict"] == expected, record
                values = {a["check"]: a["actual"] for a in record["assertions"]}
                assert values["HTTP 200"] == 200
                assert values["horizontal_overflow == false"] is (path == "/bad")
                assert values["no_console_errors"] == int(path == "/bad")
        finally:
            server.shutdown()
            worker.join(timeout=5)
