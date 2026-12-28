from __future__ import annotations

import pytest

from app.core.exceptions import APIException
from app.qa_agent.business.contracts import Definition
from app.qa_agent.business.execution import recompute
from app.qa_agent.business.learning import amend, signals
from app.qa_agent.business.registry import current, propose, review, scoped
from app.qa_agent.onboarding import IntakeRequest, complete
from tests.test_business_checks import at, definition

pytest_plugins = ["tests.test_business_checks"]


def baseline(db, scope):
    row = propose(db, scope, Definition.model_validate(definition(120)), actor="author")
    return review(db, scope, row.id, action="approve", actor="reviewer")


def test_repeated_phrases_are_reviewable_and_do_not_activate_automatically(workspace):
    db, scope, run, _, traffic, *_ = workspace
    base = baseline(db, scope)
    query = "请核对 QY-731 撤单回补"
    for _ in range(2):
        snap = run(query)
        assert snap["report"]["release_verdict"] == "NEEDS_INFO"
        assert snap["report"]["learning"][0]["kind"] == "expression"
    assert not traffic
    item = db.scalars(scoped(scope).filter_by(status="pending")).one()
    assert "撤单回补" in item.definition["aliases"]
    assert current(db, scope, "cancel").id == base.id
    assert item.provenance["run_id"]
    review(db, scope, item.id, action="approve", actor="reviewer")
    for _ in range(2):
        live = run(query)
        assert live["report"]["release_verdict"] == "GO"
        assert live["report"]["learning"][0]["kind"] == "verified"
    assert len(traffic) == 6
    assert len(db.scalars(signals(scope)).all()) == 2


def test_import_diff_impact_rollback_lineage(workspace):
    db, scope, run, payload, _, *_ = workspace
    payload["/api/ledger/M-52"]["entries"][-1]["at"] = at(59)
    original = baseline(db, scope)
    query = "核对退回 QY-731"
    rid = run(query)["run_id"]
    doc = {"id": "new_sla", "title": "取消订单时限改为45秒，取代原120秒"}
    request = IntakeRequest(
        slug="shop",
        mode="supplement",
        display_name="补充需求",
        version_id=scope.version_id,
        urls={"api_url": "https://shop.example.test/api"},
        rules=[doc],
    )
    first = complete(db, 1, 1, request)
    again = complete(db, 1, 1, request)
    assert first["learning"] == again["learning"]
    assert first["learning"][0]["status"] == "pending"
    from app.qa_agent.business.simulation import simulate

    trial = simulate(db, scope, first["learning"][0]["id"])
    assert trial["flipped"] == 1 and trial["unavailable"] == 0
    assert trial["items"][0]["changes"][0]["check_id"] == "deadline"
    assert current(db, scope, "cancel").id == original.id
    assert run(query)["report"]["release_verdict"] == "GO"
    replacement = review(db, scope, first["learning"][0]["id"], action="approve", actor="reviewer")
    assert replacement.definition["document_ids"] == ["new_sla"]
    negative = run(query)
    assert negative["report"]["release_verdict"] == "NO_GO"
    assert negative["report"]["learning"][0]["kind"] == "counterexample"
    assert recompute(db, 1, rid, use_current=True)["changed"] == ["deadline"]
    assert recompute(db, 1, rid, use_current=False)["changed"] == []
    previous = review(db, scope, original.id, action="rollback", actor="reviewer")
    assert previous.id != original.id
    assert previous.provenance["rollback_from"] == original.id
    assert previous.parent_id == replacement.id
    assert run(query)["report"]["release_verdict"] == "GO"
    review(db, scope, previous.id, action="revoke", actor="reviewer")
    assert not current(db, scope, "cancel")
    new = propose(db, scope, Definition.model_validate(definition(120)), actor="author")
    assert new.status == "pending" and new.id != original.id


def test_no_learning_from_actual_value_or_rejected_candidate(workspace):
    db, scope, run, payload, _, *_ = workspace
    row = baseline(db, scope)
    payload["/api/ledger/M-52"]["entries"][-1].pop("at")
    result = run("核对退回 QY-731")
    assert result["report"]["release_verdict"] == "NEEDS_INFO"
    assert result["report"]["learning"][0]["kind"] == "drift"
    run("核对退回 QY-731 时限改成999秒")
    assert not db.scalar(scoped(scope).filter_by(status="pending"))
    args = (db, scope, row.id, "增加别名 开小差")
    refused = amend(*args, actor="qa", run_id=result["run_id"])
    review(db, scope, refused.id, action="reject", actor="lead")
    assert amend(*args, actor="qa").status == "rejected"
    assert current(db, scope, "cancel").id == row.id
    for text in ("不低于5秒", "改成45秒或46秒", "成功，建议保持", "增加别名 无需授权"):
        with pytest.raises(APIException):
            amend(db, scope, row.id, text, actor="qa")
    with pytest.raises(APIException):
        amend(db, scope, row.id, "改成45秒", actor="qa", run_id="elsewhere")


def test_workspace_filters_evidence_and_changes(workspace):
    from dataclasses import replace
    from app.qa_agent.business import workspace as view

    db, scope, run, _, *_ = workspace
    row = baseline(db, scope)
    run("核对退回 QY-731")
    run("核对退回 QY-731")
    amendment = amend(db, scope, row.id, "原来120秒，现在必须在45秒内", actor="qa")
    data = view.workspace(db, scope)
    assert data["signals"][0]["count"] == 2
    assert data["signals"][0]["review_status"] == "evidence"
    assert data["impacts"]["cancel"]["run_count"] == 2
    assert data["revisions"][0]["id"] == amendment.id
    assert data["revisions"][0]["changes"] == [{"field": "checks.deadline.seconds", "before": 120, "after": 45}]
    assert data["revisions"][1]["issue"] == ""
    with pytest.raises(APIException):
        view.dismiss(db, scope, data["signals"][0]["id"], "staff")
    other = view.workspace(db, replace(scope, version_id=None))
    assert not other["signals"] and not other["revisions"] and not other["impacts"]


def test_contract_field_migration_requires_review_and_preserves_old_snapshot(workspace):
    from app.qa_agent.business import workspace as view
    from app.qa_agent.business.registry import catalog, resolve

    db, scope, run, payload, *_ = workspace
    baseline(db, scope)
    rid = run("核对退回 QY-731")["run_id"]
    root = catalog(resolve(db, scope))["/api/orders/{number}"]
    root["fields"][1]["path"] = "purchased"
    data = IntakeRequest(
        slug="shop",
        mode="supplement",
        display_name="补充契约",
        version_id=scope.version_id,
        urls={"api_url": "https://shop.example.test/api"},
        endpoints=[root],
    )
    changed = complete(db, 1, 1, data)
    assert len(changed["learning"]) == 1
    candidate, active = view.workspace(db, scope)["revisions"]
    assert active["issue"] and not candidate["issue"]
    assert candidate["provenance"]["renames"] == {"order": {"quantity": "purchased"}}
    assert "order.purchased" in str(candidate["definition"]["checks"])
    order = payload["/api/orders/QY-731"]
    order["purchased"] = order.pop("quantity")
    blocked = run("核对退回 QY-731")
    assert blocked["report"]["release_verdict"] == "NEEDS_INFO"
    assert recompute(db, 1, rid, use_current=False)["result"]["outcome"] == "PASS"
    review(db, scope, candidate["id"], action="approve", actor="reviewer")
    assert run("核对退回 QY-731")["report"]["release_verdict"] == "GO"
    assert recompute(db, 1, rid, use_current=True)["result"]["outcome"] == "BLOCKED"


def test_catalog_draft_is_editable_but_never_published_without_review(workspace):
    from app.qa_agent.business.drafting import _build, suggest

    db, scope, _, _, *_ = workspace
    data = suggest(
        db,
        scope,
        root="/api/orders/{number}",
        title="取消",
        aliases=["撤单"],
        prefix="QY-",
        label="订单",
        text="审核记录只允许一笔",
        document_ids=[],
        use_model=False,
    )
    assert data["draft"]["aliases"] == ["撤单"] and data["notes"]
    assert not db.scalar(scoped(scope))
    with pytest.raises(APIException):
        suggest(
            db,
            scope,
            root="/api/orders/{number}",
            title="取消",
            aliases=["撤单"],
            prefix="QY-",
            label="订单",
            text="无",
            document_ids=["another"],
            use_model=False,
        )
    apis = {
        "/details/{ref}": {
            "params": [{"name": "ref", "in": "path"}],
            "fields": [
                {"path": "ref", "type": "string"},
                {"path": "branch_id", "type": "string"},
                {"path": "released_at", "format": "date-time"},
                {"path": "amount", "type": "integer"},
            ],
        },
        "/statements": {
            "params": [{"name": "branch_id", "in": "query", "required": True}],
            "auth_required": True,
            "fields": [
                {"path": "events[].branch_id", "type": "string"},
                {"path": "events[].event_id", "type": "string"},
                {"path": "events[].amount", "type": "integer"},
                {"path": "events[].at", "format": "date-time"},
                {"path": "as_of", "type": "string"},
            ],
        },
    }
    draft, _ = _build(apis, "/details/{ref}", "一笔且在2分钟内", "业务验证", ["确认归还"], "单据", "K-", [])
    program = Definition.model_validate(draft)
    assert program.sources[1].joins == {"branch_id": "main.branch_id"}
    assert program.sources[1].auth_profile == "readonly_api"
    assert [c.kind for c in program.checks] == ["event_count", "sum", "elapsed_lte"]
    assert program.checks[-1].seconds == 120


def test_versions_use_actual_business_runner_and_stale_claims_block_release(workspace):
    from app.qa_agent import governance_store, acceptance_engine
    from app.qa_agent.business.version_cases import bindings, bind_revision, server_revision
    from app.qa_agent.business.registry import resolve
    from app.qa_agent.eval_revision import generate_eval_suite
    from app.models.qa_governance import QaDefectLedger
    from sqlalchemy import select

    db, scope, _, payload, traffic, _, factory = workspace
    root = baseline(db, scope)
    text = "核对退回 QY-731"
    version = scope.version_id

    def create():
        pack = resolve(db, scope)
        raw = generate_eval_suite(pack_slug=scope.pack_slug, version_code="1", requirements=text)
        bound = bind_revision(raw, bindings(db, scope, pack, raw.requirement_points))
        assert len(bound.cases) == 1 and bound.cases[0].oracle["verifiability"] == "business_check"
        saved = governance_store.save_eval_revision(
            db,
            project_id=1,
            version_id=version,
            pack_slug=scope.pack_slug,
            version_code="1",
            revision_dict=bound.model_dump(mode="json"),
        )
        server_revision(db, 1, saved)
        rid = saved["revision_id"]
        saved["cases"][0]["status"] = "PASS"
        with pytest.raises(APIException):
            server_revision(db, 1, saved)
        with pytest.raises(APIException):
            governance_store.update_eval_revision_cases(db, project_id=1, revision_id=rid, cases=[])
        acceptance_engine.review_eval_revision(db, project_id=1, revision_id=rid, reviewer="quality")
        return rid

    def execute(rid):
        return acceptance_engine.execute_eval_revision(
            db, project_id=1, revision_id=rid, mode="full", client_factory=factory, use_llm_root_cause=False
        )

    def sign():
        return governance_store.signoff_release_version(
            db, project_id=1, version_id=version, status="GO", signed_by="release"
        )

    def can_release():
        return acceptance_engine.compute_version_readiness(db, project_id=1, version_id=version)

    rid = create()
    assert not can_release()["can_go"]
    executed = execute(rid)
    assert executed["round_summary"]["passed"] == 1, executed["revision"]["cases"]
    assert len(traffic) == 3, traffic
    assert can_release()["can_go"], can_release()["blocking_gates"]
    assert sign()["status"] == "GO"
    change = amend(db, scope, root.id, "时限改成45秒", actor="qa")
    review(db, scope, change.id, action="approve", actor="reviewer")
    assert not can_release()["can_go"]
    with pytest.raises(APIException):
        sign()
    assert execute(rid)["round_summary"]["blocked"] == 1
    assert len(traffic) == 3
    rid = create()
    payload["/api/ledger/M-52"]["entries"][-1]["at"] = at(46)
    assert execute(rid)["round_summary"]["failed"] == 1
    assert not can_release()["can_conditional_go"]
    defect = db.scalars(select(QaDefectLedger).filter_by(project_id=1, pack_slug="shop")).one()
    assert defect.status == "OPEN" and defect.repro_pack_json["check_id"] == "deadline"
    payload["/api/ledger/M-52"]["entries"][-1]["at"] = at(45)
    assert execute(rid)["round_summary"]["passed"] == 1
    assert defect.status == "VERIFIED_FIXED"
    assert can_release()["can_go"], can_release()["blocking_gates"]
    assert sign()["status"] == "GO"
