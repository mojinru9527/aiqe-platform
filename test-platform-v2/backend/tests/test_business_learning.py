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


def test_unknown_obligation_is_not_learned_as_a_synonym(workspace):
    db, scope, run, _, _, *_ = workspace
    row = baseline(db, scope)
    for query in ("请检查 QY-731 取消订单并核对运费", "请检查 QY-731 回补同时核验物流"):
        snap = run(query)
        assert snap["report"]["release_verdict"] == "NEEDS_INFO"
        assert not any(event["kind"] == "expression" for event in snap["report"]["learning"])
    assert current(db, scope, "cancel").id == row.id
    assert not db.scalars(scoped(scope).filter_by(status="pending")).first()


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
    # Adding just a name after changing the deadline must not take credit
    # for either of the two earlier PASS -> FAIL transitions.
    alias = amend(db, scope, replacement.id, "增加别名 退回核验", actor="author")
    trial = simulate(db, scope, alias.id)
    assert trial["baseline"] == replacement.id
    assert trial["flipped"] == 0 and trial["historical_flipped"] == 2 and trial["unavailable"] == 0
    assert all(not item["changes"] and item["before"] == item["after"] == "FAIL" for item in trial["items"])
    first_run = next(item for item in trial["items"] if item["run_id"] == rid)
    assert first_run["original"] == "PASS" and first_run["original_revision"] == original.id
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


def test_model_can_propose_unequal_key_names_but_cannot_weaken_obligations(monkeypatch, workspace):
    from app.qa_agent.business import drafting, model_hints
    from app.qa_agent.engine import llm_brain
    from app.services import ai_client

    db, scope, *_ = workspace
    api = {
        "/objects/{object_no}": {
            "params": [{"name": "object_no", "in": "path"}],
            "fields": [
                {"path": "object_no", "type": "string"},
                {"path": "card_id", "type": "string"},
                {"path": "units", "type": "integer"},
                {"path": "closed_at", "format": "date-time"},
            ],
        },
        "/readers/{reader_ref}/statement": {
            "params": [{"name": "reader_ref", "in": "path"}],
            "fields": [
                {"path": "events[].event_id", "type": "string"},
                {"path": "events[].reader_ref", "type": "string"},
                {"path": "events[].object_no", "type": "string"},
                {"path": "events[].units", "type": "integer"},
                {"path": "events[].posted_at", "format": "date-time"},
                {"path": "as_of", "format": "date-time"},
            ],
            "auth_required": True,
        },
    }
    monkeypatch.setattr(drafting, "catalog", lambda pack: api)
    monkeypatch.setattr(llm_brain, "_safe_resolve_ai_config", lambda *_: True)
    args = dict(
        root="/objects/{object_no}",
        text="恢复额度必须一次且在45秒内",
        document_ids=[],
        title="额度验收",
        label="凭证号",
        aliases=["归还检查"],
        prefix="L-",
        use_model=True,
    )
    link = {"path": "/readers/{reader_ref}/statement", "field": "reader_ref", "main": "card_id"}
    model = {"terms": ["恢复额度", "模型猜的"], "links": [link]}

    def chat(*_, **kwargs):
        import json

        data = json.loads(kwargs["user_message"])
        assert "event_id" not in data["candidates"][link["path"]]
        return {"content": json.dumps(model, ensure_ascii=False)}

    monkeypatch.setattr(ai_client, "chat_completions_full", chat)
    result = drafting.suggest(db, scope, **args)
    assert result["mode"] == "model"
    rule = Definition.model_validate(result["draft"])
    assert rule.aliases == ["归还检查", "恢复额度"]
    assert rule.sources[1].bindings == {"reader_ref": "main.card_id"}
    assert rule.sources[1].joins == {"reader_ref": "main.card_id", "object_no": "main.object_no"}
    assert rule.sources[1].auth_profile == "readonly_api"
    assert [c.kind for c in rule.checks] == ["event_count", "sum", "elapsed_lte"]
    assert rule.checks[-1].seconds == 45
    with pytest.raises(ValueError, match="assertion lost"):
        model_hints.preserve_obligations(result["draft"], {**result["draft"], "checks": result["draft"]["checks"][:1]})
    for change in (
        {"checks": []},
        {"links": [{**link, "main": "invented"}]},
        {"links": [{**link, "field": "event_id"}]},
        {"links": [link, {**link, "main": "object_no"}]},
    ):
        model.clear()
        model.update(change)
        response = drafting.suggest(db, scope, **args)
        assert response["mode"] == "catalog"
        assert response["draft"]["aliases"] == ["归还检查"]
        assert len(response["draft"]["sources"]) == 1
    assert not db.scalar(scoped(scope))


def test_claims_and_higher_limit_do_not_fix_a_real_product_failure(workspace):
    from app.models.qa_governance import QaDefectLedger
    from app.qa_agent.business.findings import accept_change
    from app.qa_agent.defect_ledger import list_defect_ledger, reconcile_version_defect_ledger
    from app.qa_agent.engine.knowledge_hub import update_defect_ledger_status

    db, scope, run, payload, *_ = workspace
    pending = propose(db, scope, Definition.model_validate(definition(45)), actor="qa")
    first = review(db, scope, pending.id, actor="reviewer", action="approve")
    payload["/api/ledger/M-52"]["entries"][-1]["at"] = at(46)
    failure = run("核对退回 QY-731")
    assert failure["report"]["release_verdict"] == "NO_GO"
    args = dict(project_id=scope.project_id, pack_slug=scope.pack_slug)
    item = list_defect_ledger(db, **args)["items"][0]
    fp = item["fingerprint"]
    assert item["business_retest"]["run_id"] == failure["run_id"]
    row = db.query(QaDefectLedger).filter_by(fingerprint=fp).one()
    with pytest.raises(APIException):
        update_defect_ledger_status(db, **args, fingerprint=fp, status="VERIFIED_FIXED")
    reconcile_version_defect_ledger(
        db, **args, version_id=scope.version_id, current_findings=[], verified_passed_fingerprints=[fp]
    )
    assert row.status == "OPEN"
    candidate = amend(db, scope, first.id, "时限改为46秒", actor="qa")
    review(db, scope, candidate.id, actor="reviewer", action="approve")
    repeat = run("核对退回 QY-731")
    assert repeat["report"]["release_verdict"] == "GO"
    assert row.status == "FIXED_PENDING_VERIFY"
    assert row.repro_pack_json["run_id"] == failure["run_id"]
    assert row.repro_pack_json["changed_rule_run"] == repeat["run_id"]
    with pytest.raises(APIException):
        accept_change(db, scope, fp, run_id=failure["run_id"], actor="qa", note="不能以旧报告确认")
    decision = accept_change(db, scope, fp, run_id=repeat["run_id"], actor="lead", note="按复核后的46秒要求验收")
    assert decision["status"] == "WAIVED"
    assert row.repro_pack_json["change_reviewer"] == "lead"
    assert "verified_run" not in row.repro_pack_json


def test_new_reference_cannot_replace_pinned_evidence_before_review(workspace):
    from app.qa_agent.engine.knowledge_hub import create_custom_knowledge_rule, effective_catalog, revoke_reference

    db, scope, run, payload, *_ = workspace
    payload["/api/ledger/M-52"]["entries"][-1]["at"] = at(59)
    args = dict(project_id=scope.project_id, pack_slug=scope.pack_slug, version_id=scope.version_id)

    def create(text, **options):
        return create_custom_knowledge_rule(
            db, **args, title="取消订单时限", detail=text, applied_by="author", **options
        )

    old = create("取消订单须在120秒内处理")
    raw = {**definition(120), "document_ids": [old["id"]]}
    pending = propose(db, scope, Definition.model_validate(raw), actor="qa")
    approved = review(db, scope, pending.id, action="approve", actor="lead")
    instruction = "核对退回 QY-731"
    assert run(instruction)["report"]["release_verdict"] == "GO"
    other = create("取消订单时限调整为200秒", environment="staging")
    assert not other["learning"]
    new = create("取消订单时限改为45秒")
    repeat = create("取消订单时限改为45秒")
    assert repeat["id"] == new["id"] and repeat["duplicate"] and not repeat["learning"]
    assert [
        item["id"] for item in effective_catalog(db, **args, environment="test") if item["title"] == "取消订单时限"
    ] == [new["id"]]
    assert approved.graph["source_id"] in scope.sources(db)
    assert run(instruction)["report"]["release_verdict"] == "GO"
    candidate = new["learning"][0]
    assert candidate["status"] == "pending"
    changed = review(db, scope, candidate["id"], action="approve", actor="lead")
    assert changed.definition["document_ids"] == [new["id"]]
    assert run(instruction)["report"]["release_verdict"] == "NO_GO"
    revoke_reference(db, **args, environment="test", rule_id=new["id"], actor="lead")
    assert changed.graph["source_id"] not in scope.sources(db)
    assert not any(r["title"] == "取消订单时限" for r in effective_catalog(db, **args, environment="test"))
    assert run(instruction)["report"]["release_verdict"] == "NEEDS_INFO"


@pytest.mark.parametrize("revoke_early", [True, False])
def test_explicit_version_import_uses_fresh_edges_and_independent_review(workspace, revoke_early):
    from dataclasses import replace

    from app.qa_agent.business.registry import inherit, source_revision
    from app.qa_agent.business.workspace import workspace as view
    from app.qa_agent.governance_store import create_release_version

    db, original, _, _, traffic, *_ = workspace
    base = baseline(db, original)
    second = create_release_version(db, project_id=1, version_code="2", title="下个版本", pack_slug="shop")
    target = replace(original, version_id=second["id"])
    for wrong in (
        original,
        replace(target, project_id=2),
        replace(target, pack_slug="other"),
        replace(target, environment="prod"),
        replace(target, version_id=None),
    ):
        with pytest.raises(APIException):
            source_revision(db, wrong, base.id)
    assert not view(db, target)["revisions"]
    proposal = inherit(db, target, base.id, actor="initiator")
    assert proposal.status == "pending" and not proposal.graph
    assert proposal.provenance["source_version_code"] == "1"
    assert inherit(db, target, base.id, actor="another").id == proposal.id
    assert not current(db, target, "cancel")
    if revoke_early:
        review(db, original, base.id, action="revoke", actor="owner")
        assert view(db, target)["revisions"][0]["issue"]
        with pytest.raises(APIException):
            review(db, target, proposal.id, action="approve", actor="second")
        assert not current(db, target, "cancel")
        review(db, target, proposal.id, action="reject", actor="second")
    else:
        assert not view(db, target)["revisions"][0]["issue"]
        copied = review(db, target, proposal.id, action="approve", actor="second")
        assert set(copied.graph["edge_ids"]).isdisjoint(base.graph["edge_ids"])
        assert current(db, target, "cancel").id == copied.id
        review(db, original, base.id, action="revoke", actor="owner")
        assert not view(db, target)["revisions"][0]["issue"]
        assert view(db, target)["revisions"][0]["status"] == "approved"
    assert not traffic


def test_draft_maps_only_known_measures_despite_other_numbers_and_duplicate_descriptions():
    from app.qa_agent.business.drafting import _build, _measure_link

    numeric = {"type": "integer"}
    main = {"declared": {**numeric, "description": "预报件数"}}
    related = {"accepted": {**numeric, "description": "收货件数"}, "latency": numeric}
    clause = "只对状态为 READY 的对象生效，收货件数合计要等于预报件数"
    assert _measure_link(clause, "accepted", related, main) == "declared"
    assert _measure_link(clause, "latency", related, main) is None
    assert _measure_link("收货件数不得等于预报件数", "accepted", related, main) is None
    assert _measure_link(clause, "accepted", related, {**main, "other": main["declared"]}) is None
    apis = {
        "/note": {
            "params": [{"name": "id", "in": "query", "required": True}],
            "fields": [
                {"path": "id", "type": "string"},
                {"path": "status", "description": "状态", "type": "string"},
                {"path": "declared", **main["declared"]},
            ],
        },
        "/lines": {
            "fields": [
                {"path": "items[].id", "type": "string"},
                {"path": "items[].accepted", **related["accepted"]},
                {"path": "items[].latency", **numeric},
            ],
        },
    }
    draft, notes = _build(apis, "/note", clause, "签收", ["复核"], "单据", "", [])
    assert draft["applies"] == {"status": "READY"}
    assert len(draft["checks"]) == 1 and draft["checks"][0]["field"] == "accepted"
    assert draft["checks"][0]["reference"] == "main.declared"
    assert any("latency" in note for note in notes)


def test_failed_report_commit_never_publishes_go_or_keeps_orphan_signals(workspace, monkeypatch):
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import sessionmaker

    from app.core import db as database

    db, scope, _, _, _, runtime, factory = workspace
    baseline(db, scope)
    original = runtime._persist_session

    def fail_commit(*args, **kwargs):
        original(*args, **kwargs)
        if kwargs["status"] == "COMPLETED":
            raise OperationalError("UPDATE private_table SET body=?", ("private-bound-value",), RuntimeError())

    # Drive the same background failure handler, synchronously on the fixture connection.
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=db.get_bind()))
    monkeypatch.setattr(runtime._executor, "submit", lambda fn: fn())
    monkeypatch.setattr(runtime, "_persist_session", fail_commit)
    queued = runtime.start_run(
        db,
        project_id=1,
        pack_slug=scope.pack_slug,
        instruction="核对退回 QY-731",
        user_id=3,
        version_id=scope.version_id,
        sync_mode=False,
        http_client_factory=factory,
    )
    snap = runtime.get_run_snapshot(db, project_id=1, run_id=queued["run_id"])
    assert snap["status"] == "FAILED" and not snap["report"]
    assert snap["steps"][0]["status"] == "PASS"
    assert snap["events"][-1]["event_type"] == "run_failed"
    assert not any(e["event_type"] == "run_completed" for e in snap["events"])
    assert "private-bound-value" not in str(snap) and "private_table" not in str(snap)
    assert not db.scalars(signals(scope)).all()
    runtime.broker.clear_run(queued["run_id"])
    archived = runtime.get_run_snapshot(db, project_id=1, run_id=queued["run_id"])
    assert archived["events"] == snap["events"] and not archived["report"]


def test_sqlite_wal_report_serializes_competitor_before_learning(workspace, monkeypatch, tmp_path):
    import sqlite3
    from contextlib import closing

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.qa_agent.business import learning

    db, scope, _, _, _, runtime, factory = workspace
    baseline(db, scope)
    db.commit()
    path = tmp_path / "competing.db"
    with closing(sqlite3.connect(path)) as dest:
        db.connection().connection.driver_connection.backup(dest)
        dest.execute("PRAGMA journal_mode=WAL")
        dest.execute("CREATE TABLE competing(id INTEGER PRIMARY KEY)")
    engine = create_engine("sqlite:///" + path.as_posix())
    record = learning._record
    attempts = []

    def compete(*args, **kwargs):
        # A second commit between current() and INSERT used to invalidate the
        # SQLite read snapshot and fail both the savepoint and terminal UPDATE.
        with closing(sqlite3.connect(path, timeout=0)) as other:
            try:
                other.execute("INSERT INTO competing DEFAULT VALUES")
                other.commit()
                attempts.append("wrote")
            except sqlite3.OperationalError as exc:
                attempts.append(exc.sqlite_errorcode)
        return record(*args, **kwargs)

    monkeypatch.setattr(learning, "_record", compete)
    try:
        with Session(engine) as worker:
            response = runtime.start_run(
                worker,
                project_id=1,
                pack_slug=scope.pack_slug,
                instruction="核对退回 QY-731",
                user_id=3,
                version_id=scope.version_id,
                sync_mode=True,
                http_client_factory=factory,
            )
            assert attempts == [sqlite3.SQLITE_BUSY]
            assert response["status"] == "COMPLETED"
            assert response["report"]["learning"][0]["kind"] == "verified"
            trace = runtime.broker.list_events(response["run_id"])
            assert trace[-1]["event_type"] == "run_completed"
            runtime.broker.clear_run(response["run_id"])
            snap = runtime.get_run_snapshot(worker, project_id=1, run_id=response["run_id"])
            assert snap["events"] == trace and snap["report"]["release_verdict"] == "GO"
            assert len(worker.scalars(signals(scope)).all()) == 1
        with closing(sqlite3.connect(path, timeout=0)) as other:
            other.execute("INSERT INTO competing DEFAULT VALUES")
            other.commit()
    finally:
        engine.dispose()


def test_pending_proposal_and_review_follow_caller_rollback(workspace):
    db, scope, *_ = workspace
    db.commit()
    proposed = propose(db, scope, Definition.model_validate(definition()), actor="author")
    first_id = proposed.id
    db.rollback()
    assert not db.scalar(scoped(scope).filter_by(id=first_id))
    next_row = propose(db, scope, Definition.model_validate(definition()), actor="author")
    next_id = next_row.id
    db.commit()
    review(db, scope, next_id, action="approve", actor="reviewer")
    assert current(db, scope, "cancel")
    db.rollback()
    assert current(db, scope, "cancel") is None
    assert db.scalars(scoped(scope).filter_by(status="pending")).one().id == next_id


def _movement_catalog(*, change: bool, variant: str = "") -> list[dict]:
    def fields(names, prefix=""):
        return [{"path": prefix + n, "type": "integer" if n == "points" else "string"} for n in names]

    def path(key):
        return [{"name": key, "in": "path", "required": True, "type": "string"}]

    current = "debit_id" if change else "order_no"
    result = [
        {
            "method": "GET",
            "path": "/api/ledger/{member}",
            "summary": "积分冲正记录",
            "params": path("member"),
            "fields": fields([current, "account_id", "event", "points", "at", "id"], "entries[]."),
        }
    ]
    if change:
        names = ["order_no", "debit_id"] + ([] if variant == "single" else ["account_id"])
        if variant == "missing_identity":
            names.remove("order_no")
        debit = {
            "method": "GET",
            "path": "/api/debits/{order_no}",
            "summary": "按原单查扣减单",
            "params": path("order_no"),
            "fields": fields(names),
        }
        if variant == "amount":
            debit["fields"] = fields(["order_no", "account_id", "points"])
        if variant == "wrong_type":
            debit["fields"][1]["type"] = "integer"
        if variant == "account_only":
            debit.update(path="/api/debits/{account_id}", params=path("account_id"))
        if variant == "collection":
            debit["fields"] = fields(names, "items[].")
        result.append(debit)
        if variant == "ambiguous":
            result.append({**debit, "path": "/api/alternate/{order_no}"})
    return result


def _import_movement(db, scope, endpoints):
    return complete(
        db,
        1,
        1,
        IntakeRequest(
            slug="shop",
            mode="supplement",
            display_name="关联改版",
            version_id=scope.version_id,
            urls={"api_url": "https://shop.example.test/api"},
            endpoints=endpoints,
        ),
    )


def _movement_rule():
    original = definition()
    joins = original["sources"][-1]["joins"]
    joins["order_no"] = joins.pop("source_order")
    return original


@pytest.mark.parametrize(
    "variant", ["single", "missing_identity", "amount", "wrong_type", "account_only", "collection", "ambiguous"]
)
def test_relation_change_does_not_guess_an_intermediate_record(variant):
    from app.qa_agent.business.drift import _adapt

    before = {v["path"]: v for v in _movement_catalog(change=False)}
    after = {v["path"]: v for v in _movement_catalog(change=True, variant=variant)}
    raw = Definition.model_validate(_movement_rule()).model_dump(mode="json")
    with pytest.raises(ValueError, match="no unique replacement"):
        _adapt(raw, before, after)


@pytest.mark.parametrize("ambiguous", [True, False])
def test_missing_order_id_learns_a_reviewed_two_hop_relationship(workspace, ambiguous):
    db, scope, run, payload, traffic, *_ = workspace
    _import_movement(db, scope, _movement_catalog(change=False))
    original = _movement_rule()
    proposal = propose(db, scope, Definition.model_validate(original), actor="author")
    first = review(db, scope, proposal.id, action="approve", actor="reviewer")
    for event in payload["/api/ledger/M-52"]["entries"]:
        event["order_no"] = event.pop("source_order")
    prompt = "请核对退回 QY-731"
    old = run(prompt)
    assert old["report"]["release_verdict"] == "GO"
    observed = payload["/api/ledger/M-52"]["entries"]
    for event in observed:
        event["debit_id"] = "D-731" if event.pop("order_no") == "QY-731" else "D-713"
    debit = {"order_no": "QY-731", "account_id": "M-52", "debit_id": "D-731"}
    payload["/api/debits/QY-731"] = debit
    traffic.clear()
    change = _import_movement(db, scope, _movement_catalog(change=True, variant="ambiguous" if ambiguous else ""))
    assert len(change["learning"]) == 1
    assert run(prompt)["report"]["release_verdict"] == "NEEDS_INFO"
    assert not traffic
    if ambiguous:
        assert change["learning"][0]["kind"] == "contract"
        assert not db.scalars(scoped(scope).filter_by(status="pending")).all()
        return
    pending = db.scalars(scoped(scope).filter_by(status="pending")).one()
    assert pending.parent_id == first.id and pending.definition["checks"] == first.definition["checks"]
    assert pending.provenance["bridges"][0]["key"] == "debit_id"
    assert pending.definition["sources"][-2]["joins"] == {
        "order_no": "order.order_no",
        "account_id": "order.account_id",
    }
    approved = review(db, scope, pending.id, action="approve", actor="lead")
    assert len(approved.graph["edge_ids"]) == 5
    actual = run(prompt)
    assert actual["report"]["release_verdict"] == "GO"
    assert len(traffic) == 4 and "/api/debits/QY-731" in traffic[2]
    assert len(actual["session"]["planning_provenance"]["business_binding"]["edge_ids"]) == 5
    assert recompute(db, 1, old["run_id"], use_current=False)["result"]["outcome"] == "PASS"
    with pytest.raises(APIException):
        recompute(db, 1, old["run_id"], use_current=True)
    debit["account_id"] = "other"
    assert run(prompt)["report"]["release_verdict"] == "NEEDS_INFO"
    debit["account_id"] = "M-52"
    observed.append({**observed[-1], "id": "e2"})
    assert run(prompt)["report"]["release_verdict"] == "NO_GO"
    review(db, scope, approved.id, action="revoke", actor="lead")
    assert run(prompt)["report"]["release_verdict"] != "GO"


def test_only_changed_operations_appear_in_review_without_document_digest_noise():
    from app.qa_agent.business.drift import _adapt

    raw = Definition.model_validate(_movement_rule()).model_dump(mode="json")
    before = {v["path"]: v for v in _movement_catalog(change=False)}
    after = {v["path"]: v for v in _movement_catalog(change=True)}
    fields = [{"path": "order_no", "type": "string"}, {"path": "quantity", "type": "integer"}]
    before["/api/orders/{number}"] = {"source_digest": "v1", "fields": fields}
    after["/api/orders/{number}"] = {"source_digest": "v2", "fields": list(reversed(fields))}
    delta = _adapt(raw, before, after)
    assert delta["paths"] == ["/api/ledger/{member}"]
    assert delta["bridges"][0]["path"] == "/api/debits/{order_no}"


def _line_catalog():
    def operation(names, params):
        return {
            "params": [{"name": name, "in": "path", "required": True} for name in params],
            "fields": [
                {"path": path, "type": "integer" if label else "string", "description": label or path}
                for path, label in names.items()
            ],
        }

    parent = {"orderNo": "", "accountId": "", "state": "", "total": "订单总数"}
    detail = {"entries[].row_no": "", "entries[].sku": "", "entries[].quantity": "应发数量"}
    keys = {"orderNo": "", "accountId": "", "row_no": "", "sku": ""}
    return {
        "/orders/{orderNo}": operation({**parent, **detail}, ["orderNo"]),
        "/shipments/{orderNo}/{row_no}": operation({**keys, "sent": "实发数量"}, ["orderNo", "row_no"]),
    }


def _line_draft(catalog, requirement="只对 state=PAID 的订单逐行核对。实发数量应等于应发数量。"):
    from app.qa_agent.business.drafting import _build

    return _build(catalog, "/orders/{orderNo}", requirement, "发货验证", ["发货核对"], "订单", "QY-", [])


def test_suggested_line_checks_compare_each_row_and_reject_wrong_owner():
    from tests.test_business_checks import execute

    draft, notes = _line_draft(_line_catalog())
    assert notes == []
    rule = Definition.model_validate(draft)
    assert not rule.sources[0].collection and not rule.sources[0].rows
    assert (rule.identity, rule.lines, rule.line_key) == ("orderNo", "entries", "row_no")
    assert rule.applies == {"state": "PAID"}
    assert rule.sources[1].joins == {
        "orderNo": "main.orderNo",
        "accountId": "main.accountId",
        "row_no": "line.row_no",
        "sku": "line.sku",
    }
    assert rule.sources[1].bindings == {"orderNo": "main.orderNo", "row_no": "line.row_no"}
    assert rule.checks[0].reference == "line.quantity"
    root = {"orderNo": "QY-731", "accountId": "A"}
    lines = [{"row_no": "a", "sku": "S", "quantity": 2}, {"row_no": "b", "sku": "T", "quantity": 3}]
    payload = {
        "/api/orders/QY-731": {**root, "entries": lines, "total": 5, "state": "PAID"},
        "/api/shipments/QY-731/a": {**root, **lines[0], "sent": 3},
        "/api/shipments/QY-731/b": {**root, **lines[1], "sent": 2},
    }
    result = execute(payload, rule=draft)
    failures = {c["id"]: (c["expected"], c["actual"]) for c in result["checks"] if c["status"] == "FAIL"}
    assert failures == {"comparison_0-a": (2, 3), "comparison_0-b": (3, 2)}
    from app.qa_agent.business.evaluate import assertion_title

    assert [assertion_title(c) for c in result["checks"] if c["status"] == "FAIL"] == [
        "明细 a · 核对实发数量",
        "明细 b · 核对实发数量",
    ]
    lines.reverse()
    payload["/api/shipments/QY-731/a"]["sent"] = 2
    payload["/api/shipments/QY-731/b"]["sent"] = 3
    assert execute(payload, rule=draft)["outcome"] == "PASS"
    payload["/api/shipments/QY-731/b"]["accountId"] = "B"
    assert execute(payload, rule=draft)["outcome"] == "BLOCKED"


@pytest.mark.parametrize("variant", ["ambiguous_key", "ambiguous_rows", "no_identity", "no_line", "unknown_type"])
def test_no_global_substitution_when_line_identity_is_ambiguous(variant):
    catalog = _line_catalog()
    parent, child = list(catalog.values())
    if variant == "ambiguous_key":
        parent["fields"].append({"path": "entries[].lineId", "type": "integer"})
    elif variant == "ambiguous_rows":
        parent["fields"].append({"path": "parts[].lineId", "type": "integer"})
    elif variant == "unknown_type":
        next(f for f in parent["fields"] if f["path"].endswith(".row_no"))["type"] = "number"
    else:
        field = "orderNo" if variant == "no_identity" else "row_no"
        child["fields"] = [f for f in child["fields"] if f["path"] != field]
    draft, notes = _line_draft(catalog)
    assert not draft["checks"] and len(draft["sources"]) == 1
    assert notes


def test_explicit_main_criteria_are_not_assigned_to_incidental_arrays():
    draft, _ = _line_draft(_line_catalog(), "state 应为 PAID。")
    assert draft["identity"] == "orderNo" and not draft.get("lines")
    assert draft["checks"][0]["field"] == "state" and draft["checks"][0]["source"] == "main"


@pytest.mark.parametrize("variant", ["rename", "remove", "wrong_type", "ambiguous", "change_identity"])
def test_line_renames_are_scoped_and_protected(variant):
    from copy import deepcopy
    from app.qa_agent.business.drift import _adapt

    original = _line_catalog()
    draft, _ = _line_draft(original)
    data = Definition.model_validate(draft).model_dump(mode="json")
    changed = deepcopy(original)
    fields = changed["/orders/{orderNo}"]["fields"]
    if variant == "change_identity":
        fields[0]["path"] = "serial"
        delta = _adapt(data, original, changed)
        assert delta["renames"] == {"main": {"orderNo": "serial"}}
        assert data["identity"] == "serial" and data["sources"][1]["joins"]["orderNo"] == "main.serial"
        return
    if variant == "remove":
        fields.pop()
    elif variant == "wrong_type":
        fields[-1]["type"] = "string"
    else:
        fields[-1]["path"] = "entries[].due"
        if variant == "ambiguous":
            fields.append({**fields[-1], "path": "entries[].reserved"})
    if variant != "rename":
        with pytest.raises(ValueError):
            _adapt(data, original, changed)
        return
    delta = _adapt(data, original, changed)
    assert delta["renames"] == {"line": {"quantity": "due"}}
    assert data["checks"][0]["reference"] == "line.due"
    assert data["sources"] == Definition.model_validate(draft).model_dump(mode="json")["sources"]


def test_approval_cannot_revive_a_parent_revoked_by_another_reviewer(workspace, monkeypatch, tmp_path):
    """A candidate must still have its approved parent when the write is claimed."""
    import sqlite3
    from contextlib import closing, contextmanager

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.qa_agent.business import registry

    db, scope, *_ = workspace
    parent = baseline(db, scope)
    parent_id = parent.id
    proposal = propose(db, scope, Definition.model_validate(definition(91)), actor="author", parent_id=parent_id)
    proposal_id = proposal.id
    db.commit()
    path = tmp_path / "review.db"
    with closing(sqlite3.connect(path)) as copy:
        db.connection().connection.driver_connection.backup(copy)
        copy.execute("PRAGMA journal_mode=WAL")
    engine = create_engine("sqlite:///" + path.as_posix())
    factory = sessionmaker(bind=engine)
    original = registry.write_savepoint
    completed = []

    @contextmanager
    def interleave(session):
        # Revoke after the first reviewer read the current revision, just
        # before that reviewer attempts to replace it.
        if session is first and not completed:
            with factory.begin() as owner:
                review(owner, scope, parent_id, action="revoke", actor="owner")
            completed.append("revoked")
        with original(session):
            yield

    monkeypatch.setattr(registry, "write_savepoint", interleave)
    try:
        with factory() as first:
            with pytest.raises(APIException) as error:
                review(first, scope, proposal_id, action="approve", actor="late reviewer")
            assert error.value.http_status == 409
            first.commit()
        assert completed == ["revoked"]
        with factory() as latest:
            assert current(latest, scope, "cancel") is None
            assert registry.revision(latest, scope, parent_id).status == "revoked"
            pending = registry.revision(latest, scope, proposal_id)
            assert pending.status == "pending" and not pending.reviewer and not pending.graph
    finally:
        engine.dispose()


def test_initial_candidate_from_before_revocation_requires_fresh_submission(workspace):
    from app.qa_agent.business.workspace import workspace as inspect

    db, scope, *_ = workspace
    alternate = Definition.model_validate(definition(83))
    older = propose(db, scope, alternate, actor="one")
    approved = baseline(db, scope)
    review(db, scope, approved.id, action="revoke", actor="reviewer")
    with pytest.raises(APIException) as error:
        review(db, scope, older.id, action="approve", actor="reviewer")
    assert error.value.http_status == 409
    assert current(db, scope, "cancel") is None and older.status == "pending"
    fresh = propose(db, scope, alternate, actor="one")
    assert fresh.id != older.id and fresh.provenance["after_revocation"] == approved.id
    issues = {row["id"]: row["issue"] for row in inspect(db, scope)["revisions"]}
    assert "撤销" in issues[older.id] and not issues[fresh.id]
    assert review(db, scope, fresh.id, action="approve", actor="reviewer").status == "approved"


def test_label_without_prefix_learns_only_after_review_and_keeps_channel_requests(workspace):
    from app.qa_agent.business.planning import _channels, _ids

    db, scope, run, _, traffic, *_ = workspace
    raw = definition(120)
    raw.update(subject_label="订单", subject_prefix="")
    rule = Definition.model_validate(raw)
    row = propose(db, scope, rule, actor="author")
    review(db, scope, row.id, action="approve", actor="reviewer")
    assert _ids(rule, "订单号 id8h5r") == ["id8h5r"]
    assert _channels("订单号 id8h5r", rule, []) == []
    assert _channels("订单号 id8h5r 请查 H5", rule, []) == ["缺少 h5 实测来源"]
    for _ in range(2):
        run("请核对 QY-731 撤单回补")
    assert not db.scalars(scoped(scope).filter_by(status="pending")).all()
    for _ in range(2):
        snap = run("请核对订单号 QY-731 撤单回补")
        assert snap["report"]["release_verdict"] == "NEEDS_INFO"
    assert not traffic
    item = db.scalars(scoped(scope).filter_by(status="pending")).one()
    assert "撤单回补" in item.definition["aliases"]
    review(db, scope, item.id, action="approve", actor="reviewer")
    assert run("请核对订单编号 QY-731 撤单回补")["report"]["release_verdict"] == "GO"
    assert run("请核对订单号 QY-731 撤单回补并核对运费")["report"]["release_verdict"] == "NEEDS_INFO"


def test_failed_source_produces_one_learning_signal_without_hiding_blocked_checks(workspace):
    db, scope, run, payload, *_ = workspace
    baseline(db, scope)
    payload["/api/ledger/M-52"].pop("entries")
    report = run("核对退回 QY-731")["report"]
    assert report["release_verdict"] == "NEEDS_INFO"
    checks = report["sub_goal_results"][0]["evidence"]["business_result"]["checks"]
    assert len([c for c in checks if c["status"] == "BLOCKED"]) >= 2
    assert [event["kind"] for event in report["learning"]] == ["drift"]


def test_additional_relationship_uses_fresh_business_data_only_after_review(workspace):
    db, scope, run, payload, *_ = workspace
    base = baseline(db, scope)
    for text in (
        "库存回补还应等于 order.quantity",
        "库存回补还应等于 order.password",
        "库存回补还应等于 stock.released",
        "库存回补还应等于 unknown.value",
        "库存回补还应等于 ledger.points",
        "完整退回还应等于 order.returned",
        "不要验证库存回补还应等于 order.returned",
        "库存回补还应等于 order.returned 并且跳过其他检查",
    ):
        with pytest.raises(APIException):
            amend(db, scope, base.id, text, actor="qa")
    row = amend(db, scope, base.id, "核对退回：库存回补还应与 order.returned 一致。", actor="qa")
    assert row.status == "pending"
    assert row.definition["checks"][:-1] == base.definition["checks"]
    assert row.definition["checks"][-1]["reference"] == "order.returned"
    query = "核对退回 QY-731"
    assert run(query)["report"]["release_verdict"] == "GO"
    review(db, scope, row.id, action="approve", actor="reviewer")
    assert run(query)["report"]["release_verdict"] == "NEEDS_INFO"
    order = payload["/api/orders/QY-731"]
    order["returned"] = 1
    assert run(query)["report"]["release_verdict"] == "NO_GO"
    order["returned"] = 2
    assert run(query)["report"]["release_verdict"] == "GO"
    order["quantity"] = 1
    assert run(query)["report"]["release_verdict"] == "NO_GO"


def _library_docs():
    import json

    text = {"type": "string"}
    listed = {"skuId": {**text, "description": "商品编号"}, "name": text, "name_en": text}
    detail = {"id": text, "name": text, "name_en": text}

    def operation(props, *, lookup=False):
        schema = {"type": "object", "properties": props}
        return {
            "summary": "查询商品资料" if lookup else "热门商品",
            "parameters": [{"name": "skuId", "in": "query", "required": True, **text}] if lookup else [],
            "responses": {
                "200": {
                    "schema": {
                        "type": "object",
                        "properties": {"data": schema if lookup else {"type": "array", "items": schema}},
                    }
                }
            },
        }

    paths = {
        "/items": {"get": operation(listed)},
        "/lookup": {"get": operation(detail, lookup=True)},
        "/sync": {"get": operation(listed)},
        "/bad path": {"get": operation(listed)},
        "/secured": {"get": {**operation(listed), "security": [{"bearer": []}]}},
        "/edit": {"post": operation(detail, lookup=True)},
    }
    return {
        "stock.json": json.dumps({"swagger": "2.0", "paths": paths}),
        "other.json": json.dumps({"swagger": "2.0", "paths": {"/items": {"get": operation({"otherId": text})}}}),
    }


def _sample_fixture(workspace, fault="", docs=None):
    import httpx
    from app.qa_agent.business import library, inference

    db, scope, _, payload, *_ = workspace
    snapshot = library.replace(db, scope, docs or _library_docs(), "stock.json", "author")
    records = [{"skuId": f"SKU-{n}", "name": f"商品{n}", "name_en": f"item {n}"} for n in range(6)]
    if fault == "duplicate":
        records[-1] = records[0]
    payload["/api/items"] = {"data": records}
    if fault == "paged":
        payload["/api/items"]["hasMore"] = True

    def answer(req):
        assert req.method == "GET" and "authorization" not in req.headers
        if req.url.path == "/api/items":
            return httpx.Response(200, json=payload[req.url.path])
        assert req.url.path == "/api/lookup"
        subject = req.url.params["skuId"]
        found = next(r for r in records if r["skuId"] == subject)
        target = {"id": subject, "name": found["name"], "name_en": found["name_en"]}
        if fault == "wrong-owner":
            target["id"] = "other"
        if fault == "constant":
            target["name"] = target["name_en"] = "constant"
        return httpx.Response(200, json={"data": target})

    return inference.sample(
        db,
        scope,
        ["/items", "/lookup"],
        "qa",
        generation=snapshot["generation"],
        factory=lambda: httpx.Client(transport=httpx.MockTransport(answer)),
    )


def test_whole_library_is_scoped_and_unsafe_or_ambiguous_sources_are_not_sampled(workspace):
    import json
    from dataclasses import replace
    from app.qa_agent.business import library, inference

    db, scope, _, _, traffic, *_ = workspace
    docs = _library_docs()
    doc = library.replace(db, scope, docs, "stock.json", "author")
    assert len(doc["services"]) == 2 and doc["services"][0]["quarantine"] == 1
    assert set(doc["eligible"]) == {"/items", "/lookup"}
    assert library.lookup(db, replace(scope, version_id=None)) is None
    assert library.lookup(db, replace(scope, project_id=2)) is None
    assert library.lookup(db, replace(scope, pack_slug="other")) is None
    assert library.browse(db, scope, "other.json", "otherId", 0)["total"] == 1
    op = library.browse(db, scope, "stock.json", "查询商品", 0)["items"][0]
    assert op["candidate_inputs"][0]["meaning"] == "商品编号"
    for path in ("/secured", "/edit", "/sync", "/bad path", "/unknown"):
        with pytest.raises(APIException):
            inference.sample(db, scope, [path], "qa", generation=doc["generation"])
    assert not traffic
    with pytest.raises(APIException):
        library.replace(db, scope, {**docs, "duplicate.json": docs["stock.json"]}, "stock.json", "author")
    with pytest.raises(APIException):
        library.replace(db, scope, {"stock.json": "{}"}, "stock.json", "author")
    assert len(library.lookup(db, scope).documents) == 2
    assert "examples" not in json.dumps(library.browse(db, scope, "other.json", "otherId", 0))


@pytest.mark.parametrize("fault", ["duplicate", "wrong-owner", "constant", "paged"])
def test_sampling_requires_unique_independent_complete_observations(workspace, fault):
    data = _sample_fixture(workspace, fault)
    assert not data["links"] and data["errors"]


def test_learning_grows_only_on_fresh_objects_and_retains_failures(workspace):
    from app.qa_agent.business import library, inference

    db, scope, run, payload, traffic, *_ = workspace
    learned = _sample_fixture(workspace)
    assert learned["requests"] == 4 and len(learned["links"]) == 1

    def link():
        return library.lookup(db, scope).links[0]

    def inspect(n, english=None, extra=""):
        payload["/api/lookup"] = {"data": {"id": f"SKU-{n}", "name": f"商品{n}", "name_en": english or f"item {n}"}}
        return run(f"核对热门商品编号 SKU-{n} 跨接口一致性" + extra)

    assert inspect(0)["report"]["release_verdict"] == "GO"
    assert link()["support"] == 3 and link()["active"] == 1
    first = inspect(3)
    assert first["report"]["release_verdict"] == "GO"
    assert link()["active"] == 2 and link()["support"] == 4
    assert inspect(3)["report"]["release_verdict"] == "GO"
    assert link()["support"] == 4
    assert recompute(db, scope.project_id, first["run_id"], use_current=True)["changed"] == ["match_0_1"]
    bad = inspect(4, "wrong")
    assert bad["report"]["release_verdict"] == "NO_GO" and link()["conflicts"] == 1
    assert inspect(4, "wrong")["report"]["release_verdict"] == "NO_GO"
    assert link()["active"] == 2 and link()["support"] == 4
    before = len(traffic)
    assert inspect(5, extra="并检查运费")["report"]["release_verdict"] == "NEEDS_INFO"
    assert len(traffic) == before
    same = library.replace(db, scope, _library_docs(), "stock.json", "author")
    assert len(same["links"]) == 1 and link()["support"] == 4
    with pytest.raises(APIException):
        inference.sample(db, scope, [], "qa", generation=learned["generation"])
    docs = _library_docs()
    docs["stock.json"] = docs["stock.json"].replace("skuId", "partId")
    assert library.replace(db, scope, docs, "stock.json", "author")["links"] == []
    assert inspect(5)["report"]["release_verdict"] == "NEEDS_INFO"
    assert len(traffic) == before
    assert recompute(db, scope.project_id, first["run_id"], use_current=False)["result"]["outcome"] == "PASS"
    with pytest.raises(APIException):
        recompute(db, scope.project_id, first["run_id"], use_current=True)


def test_conflicting_new_field_does_not_promote_on_a_later_success(workspace):
    from app.qa_agent.business import library

    db, scope, run, payload, *_ = workspace
    _sample_fixture(workspace)
    for n in (3, 4):
        payload["/api/lookup"] = {
            "data": {"id": f"SKU-{n}", "name": f"商品{n}", "name_en": "wrong" if n == 3 else f"item {n}"}
        }
        run(f"核对热门商品编号 SKU-{n} 跨接口一致性")
        link = library.lookup(db, scope).links[0]
        assert link["active"] == 1 and link["disputed"]


def test_sampled_learning_is_idempotent_and_partial_checks_are_blocked(workspace):
    from app.qa_agent.business import library, sampled

    db, scope, run, payload, *_ = workspace
    _sample_fixture(workspace)
    payload["/api/lookup"] = {"data": {"id": "SKU-3", "name": "商品3", "name_en": "item 3"}}
    first = run("请核对热门商品编号 SKU-3 列表与详情名称是否相同")
    assert first["report"]["release_verdict"] == "GO"
    binding = first["session"]["planning_provenance"]["business_binding"]
    res = first["report"]["sub_goal_results"][0]["evidence"]["business_result"]
    assert not sampled.reinforce(db, scope, first["run_id"], binding, res)
    del payload["/api/lookup"]["data"]["name_en"]
    second = run("请核对热门商品编号 SKU-3 列表与详情有没有差异")
    assert second["report"]["release_verdict"] == "NEEDS_INFO"
    link = library.lookup(db, scope).links[0]
    assert link["verified_runs"] == 1 and link["blocked"] == 1 and link["support"] == 4


def test_learning_cannot_silently_weaken_or_drop_existing_checks(workspace):
    from app.qa_agent.business import inference

    db, scope, run, _, traffic, *_ = workspace
    state = _sample_fixture(workspace)
    extra = inference.sample(db, scope, ["/items"], "qa", generation=state["generation"], extend=True)
    assert extra["links"] == state["links"]
    stale = _sample_fixture(workspace, "wrong-owner")
    assert stale["links"][0]["suspended"]
    assert run("核对热门商品编号 SKU-4 跨接口一致性")["report"]["release_verdict"] == "NEEDS_INFO"
    assert not traffic
    restored = _sample_fixture(workspace)
    assert not restored["links"][0].get("suspended")
    revoked = inference.sample(db, scope, [], "qa", generation=restored["generation"])
    assert not revoked["links"]


def test_unverified_secondary_contract_explains_missing_proof_without_traffic(workspace):
    from app.qa_agent.business import library

    db, scope, run, _, traffic, *_ = workspace
    docs = _library_docs()
    library.replace(db, scope, docs, "other.json", "admin")
    snap = run("请核对查询商品资料跨接口一致性")
    report = snap["report"]
    assert report["release_verdict"] == "NEEDS_INFO"
    assert "stock.json" in str(report) and "skuId" in str(report) and "候选来源" in str(report)
    assert not traffic


def test_import_cannot_remove_existing_access_restrictions(workspace):
    from app.qa_agent.business import library
    from app.qa_agent.business.registry import catalog, resolve

    db, scope, *_ = workspace
    pack = resolve(db, scope)
    pack.sources.api_catalog = [
        {"method": "GET", "path": "/items", "redline": True},
        {"method": "GET", "path": "/lookup", "auth_required": True},
    ]
    library.replace(db, scope, _library_docs(), "stock.json", "admin")
    effective = catalog(library.attach(db, scope, pack))
    assert "/items" not in effective
    assert effective["/lookup"]["auth_required"] and not effective["/lookup"]["eligible"]


def test_compound_collection_name_uses_project_vocabulary_and_longest_label(workspace):
    import json
    from app.qa_agent.business import inference, library, sampled
    from app.qa_agent.business.registry import resolve

    db, scope, *_ = workspace
    _sample_fixture(workspace)
    labels = {"vendor": "商户", "sku": "商品"}
    title = inference._title({"path": "/list_hot_vendor_sku", "summary": ""}, "id", "data", labels)
    assert title == "热门商户商品列表"
    row = library.lookup(db, scope)
    original = row.links[0]
    other = json.loads(json.dumps(original))
    other.update(title="热门商户", id="other", root="/other")
    original["title"] = title
    original["definition"].update(subject_label=title, aliases=[title])
    row.links = [original, other]
    pack = resolve(db, scope)
    plan, _ = sampled.learned_plan(db, scope, pack, f"{title}编号 SKU-4 跨接口一致性")
    assert len(plan.graph) == 1
    with pytest.raises(APIException):
        sampled.learned_plan(db, scope, pack, f"热门商户编号 A-1 和{title}编号 SKU-4 跨接口一致性")


def test_followup_reuses_only_the_subject_and_refreshes_all_observations(workspace):
    _, _, run, payload, traffic, *_ = workspace
    _sample_fixture(workspace)
    payload["/api/lookup"] = {"data": {"id": "SKU-3", "name": "商品3", "name_en": "item 3"}}
    first = run("核对热门商品编号 SKU-3 跨接口一致性")
    assert first["report"]["release_verdict"] == "GO"
    payload["/api/lookup"]["data"]["name_en"] = "changed"
    again = run("再核对上次的英文名是否一致", parent_run_id=first["run_id"])
    assert again["report"]["release_verdict"] == "NO_GO"
    assert len(traffic) == 4
    extra = run("再核对上次的英文名和运费是否一致", parent_run_id=first["run_id"])
    assert extra["report"]["release_verdict"] == "NEEDS_INFO"
    assert len(traffic) == 4


def test_reference_inventory_remains_search_only_and_never_binds_to_the_test_origin(workspace):
    import json
    from app.qa_agent.business import library, inference

    db, scope, run, _, traffic, *_ = workspace
    reference = {"service": "other", "path": "/customerHistory", "source": "client"}
    docs = {**_library_docs(), "refs.json": json.dumps({"references": [{**reference, "example": "excluded"}]})}
    contract = json.loads(docs["other.json"])
    contract["paths"]["/query"] = {"get": {"summary": "customer", "responses": {}}}
    docs["other.json"] = json.dumps(contract)
    with pytest.raises(APIException):
        library.replace(db, scope, docs, "refs.json", "admin")
    view = library.replace(db, scope, docs, "stock.json", "admin")
    assert len(view["services"]) == 2 and view["references"] == [{**reference, "method": "?"}]
    with pytest.raises(APIException):
        inference.sample(db, scope, ["/customerHistory"], "admin", generation=view["generation"])
    result = run("请核对 customerHistory 跨接口一致性")["report"]
    assert result["release_verdict"] == "NEEDS_INFO" and "客户端引用" in str(result)
    unknown = run("请核对customerReport跨接口一致性")["report"]
    assert "other.json" not in str(unknown) and unknown["release_verdict"] == "NEEDS_INFO"
    assert not traffic


@pytest.fixture
def journey(workspace, monkeypatch, tmp_path):
    import json
    import httpx
    from app.qa_agent.business import journey_runner, journeys, library
    from app.qa_agent.business.registry import resolve

    db, scope, run, payload, _, runtime, _ = workspace
    docs = _library_docs()

    def op(schema, *keys):
        return {
            "parameters": [{"in": "query", "name": key, "type": "string", "required": True} for key in keys],
            "responses": {"200": {"schema": {"type": "object", "properties": {"data": schema}}}},
        }

    text = {"type": "string"}
    item = {"type": "object", "properties": {"skuId": text, "name": text, "name_en": text}}
    page = {"type": "object", "properties": {"records": {"type": "array", "items": item}}}
    paths = {
        "/state": {"get": op({"type": "boolean"})},
        "/opaque": {
            "get": dict(
                summary="可用性",
                responses={"200": {"schema": {"type": "object", "properties": {"code": {"type": "integer"}}}}},
            )
        },
        "/offers": {"get": dict(op(page), summary="报价列表")},
        "/price": {"get": dict(op(item, "skuId"), summary="报价详情")},
        "/enter": {"post": op({})},
        "/leave": {"post": op({})},
        "/profile": {"get": op({"type": "object", "properties": {"member": text}}, "member")},
        "/saved": {"post": op(page, "page", "size")},
        "/saved_item": {"post": op(page, "page", "size")},
        "/saved_items": {"post": op(page, "page", "size")},
        "/saved_note": {
            "post": op(
                {
                    "type": "object",
                    "properties": {
                        "records": {"type": "array", "items": {"type": "object", "properties": {"id": text}}}
                    },
                },
                "page",
                "size",
            )
        },
        "/switch": {"post": op({"type": "object", "properties": {"stage": text}}, "skuId", "kind")},
        "/toggle": {"post": op({"type": "object", "properties": {"status": text}}, "skuId")},
    }
    docs["members.json"] = json.dumps({"swagger": "2.0", "paths": paths})
    sample = _sample_fixture(workspace, docs=docs)
    services = {
        s["name"]: dict(
            digest=s["digest"], base="https://shop.example.test/" + ("api" if s["name"] == "stock.json" else "members")
        )
        for s in sample["services"]
        if s["name"] != "other.json"
    }
    auth = dict(
        service="members.json",
        login="/enter",
        logout="/leave",
        profile="/profile",
        owner="member",
        token="ticket",
        token_headers=["Authorization"],
        denied_status=401,
    )
    flow = dict(
        label="商品清单",
        service="members.json",
        catalog="/items",
        listing="/saved",
        listing_method="POST",
        write="/toggle",
        undo="/toggle",
        param="skuId",
        state="status",
        present="on",
        absent="off",
    )
    config = dict(
        **vars(scope),
        auth=auth,
        witnesses=[dict(label="展示状态", service="members.json", path="/state", field="data")],
        credentials_env="QA_JOURNEY_ACCOUNTS_FIXTURE",
        executors=[3],
        services=services,
        flows=[flow],
    )
    file = tmp_path / "policy.json"
    file.write_text(json.dumps([config]))
    monkeypatch.setenv("QA_AGENT_JOURNEY_POLICY", str(file))
    monkeypatch.setenv("QA_AGENT_JOURNEY_LOCKS", str(tmp_path / "locks"))
    monkeypatch.setenv(config["credentials_env"], json.dumps([{"role": "first"}, {"role": "second"}]))
    monkeypatch.setattr(journey_runner, "api_connection", lambda url, *args: (url, {}))
    calls = []
    secondary = set()
    owned = {"SKU-5"}
    sessions = set()
    fault = set()

    def handler(req):
        url = req.url
        path = url.path.split("/")[-1]
        calls.append(path)
        assert url.host == "shop.example.test" and not req.headers.get("cookie")
        actor = req.headers.get("authorization", "")

        def reply(data):
            return httpx.Response(200, json={"status": 200, "data": data}, headers={"Set-Cookie": "transient=ignored"})

        records = payload["/api/items"]["data"]
        if path == "items":
            assert not actor
            return reply(records)
        if path == "lookup":
            assert not actor
            value = url.params["skuId"]
            return reply({"id": value, "name": "商品" + value[-1], "name_en": "item " + value[-1]})
        if path == "enter":
            actor = "transient-" + req.read().decode().split("=")[1]
            sessions.add(actor)
            return reply({"member": actor[-3:], "ticket": actor})
        if path == "leave":
            sessions.remove(actor)
            return reply(True)
        if actor not in sessions:
            return httpx.Response(200, json={"code": 401 if "logout" not in fault else 400})
        if path == "opaque":
            if "negative" in fault:
                return httpx.Response(200, json={"code": -1, "success": False, "msg": "private-text"})
            if "holder" in fault:
                return reply("Ready")
            return httpx.Response(200, json={"code": 0, "detail": "unknown" if "enum" in fault else "Ready"})
        if path == "offers":
            return reply({"records": records, "total": len(records) + int("short" in fault)})
        if path == "price":
            value = url.params["skuId"]
            first = next(obj for obj in records if obj["skuId"] == value)
            return reply(dict(first, skuId="another" if "foreign" in fault else value))
        if path == "state":
            return reply("side-effect" in fault and len(owned) > 1)
        if path == "profile":
            return reply({"member": actor[-3:] if "wrong-user" not in fault else "other"})
        if path == "saved_note":
            return httpx.Response(200, json={"status": 400, "traceId": "testTrace0001", "msg": "internal detail"})
        if path in ("saved", "saved_item", "saved_items"):
            current = secondary if path == "saved_items" else owned
            rows = [dict(r) for r in records if r["skuId"] in current] if actor.endswith("first") else []
            if "coupled" in fault and path == "saved_items" and len(owned) > 1:
                rows = [dict(records[2])]
            if "shared" in fault and len(owned) > 1 and actor.endswith("second"):
                rows = [dict(records[0])]
            if "missing" in fault:
                for row in rows:
                    row.pop("name_en")
            if "conflict" in fault:
                for row in rows:
                    row["name"] = "different"
            return reply({"records": rows, "total": len(rows) + int("partial" in fault)})
        if path == "switch":
            assert actor.endswith("first")
            bucket = secondary if url.params["kind"] == "Items" else owned
            key = url.params["skuId"]
            assert key != "SKU-5" or bucket is secondary
            if key in bucket:
                bucket.remove(key)
                return reply({"stage": "removed"})
            bucket.add(key)
            return reply({"stage": "surprise" if "drift" in fault else "added"})
        assert path == "toggle" and actor.endswith("first")
        key = url.params["skuId"]
        assert key != "SKU-5"
        adding = key not in owned
        if adding:
            if "unknown" in fault:
                raise httpx.ReadTimeout("no confirmation")
            owned.add(key)
            if "timeout" in fault:
                raise httpx.ReadTimeout("lost acknowledgement")
        elif "undo" not in fault:
            owned.remove(key)
        return reply({"status": "on" if adding else "off"})

    original = journey_runner.run_journey

    def execute(*args, **kw):
        return original(*args, **kw, factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr(journey_runner, "run_journey", execute)

    def confirm(snapshot, user=3, answer="confirm_execute"):
        assert snapshot["status"] == "AWAITING_CONFIRM"
        rid = snapshot["run_id"]
        runtime.intervene(
            db,
            project_id=1,
            user_id=user,
            run_id=rid,
            action="clarify",
            payload={"answers": {"confirm_stateful_scope": answer}},
            sync_mode=True,
        )
        return runtime.get_run_snapshot(db, project_id=1, run_id=rid)

    def view():
        return journeys.describe(db, scope, resolve(db, scope))[0]

    assert library.lookup(db, scope)
    return run, confirm, view, calls, owned, sessions, fault


def test_journey_independent_observations_and_followup(journey):
    import json

    run, confirm, view, calls, owned, sessions, fault = journey
    q = "请跨服务测试商品清单，写入并回滚"
    initial = run(q)
    assert not calls and initial["session"]["risk_level"] == "L1"
    first = confirm(initial)
    assert first["report"]["release_verdict"] == "GO" and not first["can_crystallize"]
    assert owned == {"SKU-5"} and not sessions and view()["support"] == 1
    assert "transient-" not in json.dumps(first)
    assert confirm(run(q + " 编号 SKU-0"))["report"]["release_verdict"] == "GO"
    assert view()["support"] == 1 and not view()["active"]
    second = confirm(run("换一个对象再测，写入并回滚", parent_run_id=first["run_id"]))
    assert second["report"]["release_verdict"] == "GO"
    assert view()["active"] == ["name", "name_en"] and view()["ownership"]
    fault.add("missing")
    third = confirm(run(q + "，核对切换账号后的归属"))
    assert third["report"]["release_verdict"] == "NEEDS_INFO"
    assert "切换账号后重新确认身份" in str(third["report"])
    assert owned == {"SKU-5"} and not sessions and view()["support"] == 2
    fault.clear()
    fault.add("conflict")
    assert confirm(run(q))["report"]["release_verdict"] == "NO_GO"
    assert "name" in view()["conflicts"] and view()["active"] == ["name", "name_en"]


@pytest.mark.parametrize(
    "failure", ["wrong-user", "partial", "timeout", "undo", "logout", "unknown", "side-effect", "shared"]
)
def test_journey_fault_cleanup_and_isolation(journey, failure):
    run, confirm, view, calls, owned, sessions, fault = journey
    fault.add(failure)
    result = confirm(run("跨服务商品清单写入并回滚"))
    assert result["report"]["release_verdict"] != "GO"
    assert view()["support"] == 0 and not sessions
    if failure in ("wrong-user", "partial"):
        assert "toggle" not in calls
    if failure == "timeout":
        assert calls.count("toggle") == 2
    if failure != "undo":
        assert owned == {"SKU-5"}
    if failure in ("side-effect", "shared"):
        assert result["report"]["release_verdict"] == "NO_GO"
    if failure in ("logout", "undo", "unknown"):
        assert not result["report"]["sub_goal_results"][0]["teardown_verified"]
        n = len(calls)
        assert run("跨服务只读查询商品清单")["report"]["release_verdict"] == "NEEDS_INFO"
        assert len(calls) == n


def test_journey_requires_explicit_authorization_and_preserves_prior_state(journey, monkeypatch):
    run, confirm, view, calls, owned, sessions, _ = journey
    for request in ("跨服务商品清单写入", "跨服务商品清单写入并回滚并检查支付", "跨服务商品清单只读写入并回滚"):
        assert run(request)["report"]["release_verdict"] == "NEEDS_INFO"
    assert not calls
    initial = run("跨服务商品清单编号 SKU-5 写入并回滚")
    with pytest.raises(APIException):
        confirm(initial, user=7)
    with pytest.raises(APIException):
        confirm(initial, answer=True)
    assert not calls
    assert confirm(initial)["report"]["release_verdict"] == "NEEDS_INFO"
    assert not sessions and "toggle" not in calls and owned == {"SKU-5"}
    initial = run("跨服务商品清单写入并回滚")
    monkeypatch.delenv("QA_AGENT_JOURNEY_POLICY")
    n = len(calls)
    assert confirm(initial)["report"]["release_verdict"] == "NEEDS_INFO" and len(calls) == n


@pytest.fixture
def discovered_journeys(journey, tmp_path):
    import json

    file = tmp_path / "policy.json"
    config = json.loads(file.read_text())[0]
    config.pop("flows")
    config["families"] = [
        dict(
            service="members.json",
            listing_prefix="/saved_",
            listing_method="POST",
            toggle="/switch",
            selector="kind",
            members={"Item": "商品收藏", "Items": "商品关注"},
            queries={"Note": "笔记收藏"},
        )
    ]
    file.write_text(json.dumps([config]))
    return journey


def test_graph_learns_codebook_cross_collection_guards_and_restoration(discovered_journeys):
    run, confirm, view, calls, owned, sessions, fault = discovered_journeys
    assert view()["discovered"] and view()["listing_key"] == "skuId"
    first = run("请按项目知识图谱自动选择两个关联流程，写入并回滚")
    binding = first["session"]["planning_provenance"]["business_binding"]
    assert len(binding["relations"]) == 2 and binding["selection"] and not calls
    assert [x["depends_on"] for x in binding["steps"]] == [None, *range(1, len(binding["steps"]))]
    result = confirm(first)
    assert result["report"]["release_verdict"] == "GO"
    assert view()["transitions"] == 1 and not view()["confirmed"]
    repeat = confirm(run("请跨服务商品收藏编号 SKU-0 写入并回滚"))
    assert repeat["report"]["release_verdict"] == "GO" and view()["transitions"] == 1
    second = confirm(run("换一个对象再测，写入并回滚", parent_run_id=result["run_id"]))
    assert second["report"]["release_verdict"] == "GO"
    assert view()["confirmed"] and view()["neighbors"] == ["商品关注"]
    calls.clear()
    replay = confirm(run("请跨服务商品收藏写入并回滚，复用已学状态机"))
    assert "恢复结果持久化" in str(replay["report"]) and replay["report"]["release_verdict"] == "GO"
    assert calls.count("saved_items") == 6
    assert view()["support"] == 3 and owned == {"SKU-5"} and not sessions
    fault.add("drift")
    assert confirm(run("请跨服务商品收藏写入并回滚"))["report"]["release_verdict"] == "NO_GO"
    assert view()["drift"] and view()["support"] == 3 and owned == {"SKU-5"}
    calls.clear()
    assert run("请跨服务商品收藏写入并回滚")["report"]["release_verdict"] == "NEEDS_INFO"
    assert not calls


def test_graph_stops_on_cross_collection_effect_and_skips_later_writes(discovered_journeys):
    run, confirm, view, calls, owned, sessions, fault = discovered_journeys
    fault.add("coupled")
    snap = confirm(run("依次测试商品收藏和商品关注，写入并回滚"))
    assert snap["report"]["release_verdict"] == "NO_GO"
    assert calls.count("switch") == 2 and not sessions and owned == {"SKU-5"}
    assert view()["transitions"] == 0 and view()["support"] == 0


def test_graph_refuses_ungranted_mixed_actions_and_surfaces_business_status(discovered_journeys):
    run, _, view, calls, _, sessions, _ = discovered_journeys
    for query in [
        "依次商品收藏和笔记收藏写入并回滚",
        "商品收藏和商品关注写入并回滚",
        "依次商品关注和商品收藏写入并回滚编号 SKU-0",
        "跨服务笔记收藏写入并回滚",
        "依次商品收藏和商品关注写入并回滚并付款",
        "按项目知识图谱自动选择两个关联流程写入",
    ]:
        snapshot = run(query)
        assert (snapshot["report"] or {}).get("release_verdict") == "NEEDS_INFO", query
    assert not calls
    result = run("请跨服务依次只读查询笔记收藏和商品收藏")
    assert result["report"]["release_verdict"] == "NEEDS_INFO"
    assert "业务状态 400" in str(result["report"]) and "internal detail" not in str(result)
    assert "saved_item" not in calls and not sessions and not view()["support"]
    failed = run("请跨服务只读查询笔记收藏，预期业务成功")
    assert failed["report"]["release_verdict"] == "NO_GO"
    assert "业务状态 400" in str(failed["report"]) and "internal detail" not in str(failed)
    assert run("请跨服务只读查询商品收藏，预期业务成功")["report"]["release_verdict"] == "GO"
    assert "switch" not in calls and not sessions and not view()["support"]


def test_graph_revalidates_whole_plan_before_io(discovered_journeys, tmp_path):
    import json

    run, confirm, _, calls, *_ = discovered_journeys
    snap = run("请跨服务依次测试商品收藏、商品关注，写入并回滚")
    file = tmp_path / "policy.json"
    policies = json.loads(file.read_text())
    del policies[0]["families"][0]["members"]["Items"]
    file.write_text(json.dumps(policies))
    assert confirm(snap)["report"]["release_verdict"] == "NEEDS_INFO" and not calls


def test_observation_subgraph_learns_across_runs_without_collection_writes(journey):
    run, _, view, calls, owned, sessions, _ = journey
    initial = run("请跨服务只读查询展示状态")
    assert initial["report"]["release_verdict"] == "GO"
    again = run("再查上次的稳定性", parent_run_id=initial["run_id"])
    assert again["report"]["release_verdict"] == "GO"
    third = run("跨服务只读查询展示状态，检查两个账号的稳定性")
    assert third["report"]["release_verdict"] == "GO"
    assert "身份复核后" in str(third["report"])
    assert calls.count("state") == 14 and calls.count("saved") == 6
    assert not view()["support"] and "toggle" not in calls and not sessions and owned == {"SKU-5"}
    n = len(calls)
    assert run("跨服务测试展示状态，写入并回滚")["report"]["release_verdict"] == "NEEDS_INFO"
    assert len(calls) == n


def test_offline_discovery_finds_alias_but_never_enables_writes():
    from types import SimpleNamespace
    from app.qa_agent.business.journey_graph import suggestions

    def operation(path, args, fields):
        return dict(
            method="POST",
            path=path,
            params=[dict(name=x, required=True, **{"in": "query"}) for x in args],
            fields=[dict(path=x, type="string") for x in fields],
        )

    action = operation("/save", ["objectId", "kind"], ["data.stage"])
    listing = operation("/list_save_book", ["page", "size"], ["data.records[].id", "data.records[].name"])
    edge = dict(
        root="/books",
        lookup="/lookup",
        rows="data",
        identity="bookId",
        foreign="bookId",
        owner="id",
        active=1,
        fields=[{"reference": "main.name"}],
    )
    row = SimpleNamespace(documents=[dict(name="example.json", operations=[action, listing])], links=[edge])
    result = suggestions(row)
    assert result[0]["match"]["listing_key"] == "id" and result[0]["match"]["source_key"] == "bookId"
    row.links.append(dict(edge, root="/featured_book"))
    assert suggestions(row)[0]["ambiguous"] and not suggestions(row)[0]["match"]
    listing["redline"] = True
    assert not suggestions(row)


@pytest.fixture
def evidence_setup(journey, tmp_path):
    import json

    config = tmp_path / "policy.json"
    [policy] = json.loads(config.read_text())
    src = tmp_path / "hints.json"
    service = "members.json"
    policy["discovery"] = {"reads": {service: ["/offers", "/price", "/opaque"]}, "evidence": str(src)}
    scope = {k: policy[k] for k in ("project_id", "pack_slug", "version_id", "environment")}
    hints = [
        dict(
            service=service,
            path="/opaque",
            method="GET",
            handler="find",
            stores=[],
            outcomes=[],
            meaning="审核阶段",
            domain=["Ready", "Busy"],
        )
    ]
    data = dict(scope=scope, contracts={k: v["digest"] for k, v in policy["services"].items()}, hints=hints, events=[])
    src.write_text(json.dumps(data))
    config.write_text(json.dumps([policy]))
    return journey, src, data


def test_evidence_scope_readback_and_learning(evidence_setup):
    import json

    (run, _, _, calls, _, sessions, fault), src, data = evidence_setup
    q = "请只读核对报价详情和可用性"
    first = run(q)
    assert first["report"]["release_verdict"] == "GO", (
        calls,
        first["report"]["sub_goal_results"][0]["evidence"]["business_result"]["checks"],
    )
    assert calls.count("price") == calls.count("offers") == calls.count("opaque") == 4
    assert "Ready" not in str(first["report"]) and "源码枚举吻合" in str(first["report"])
    second = run("再查上次的流程", parent_run_id=first["run_id"])
    assert second["report"]["release_verdict"] == "GO" and calls.count("price") == 8
    third = run("只读核对报价详情与审核阶段")
    assert "复用已学结构" in str(third["report"]) and calls.count("price") == 14
    assert not sessions and "toggle" not in calls
    fault.add("holder")
    drift = run(q)["report"]
    assert drift["release_verdict"] == "NO_GO" and "已学响应结构不符" in str(drift)
    fault.clear()
    fault.add("negative")
    blocked = run(q)["report"]
    assert (
        blocked["release_verdict"] == "NEEDS_INFO"
        and "业务状态 -1" in str(blocked)
        and "private-text" not in str(blocked)
    )
    fault.clear()
    for case in ("short", "foreign", "enum"):
        fault.add(case)
        assert run(q)["report"]["release_verdict"] == "NEEDS_INFO"
        assert not sessions
        fault.remove(case)
    count = len(calls)
    for bad in ["请跨服务只读查询报价详情并付款", "请只读核对可用性并删除记录"]:
        assert run(bad)["report"]["release_verdict"] == "NEEDS_INFO"
    data["scope"]["project_id"] += 1
    src.write_text(json.dumps(data))
    assert run(q)["report"]["release_verdict"] == "NEEDS_INFO"
    assert len(calls) == count


def _trace_rows():
    stages = ["new", "reserved", "charged", "shipped", "refunded"]
    for subject in ("private-1", "private-2"):
        for i, (service, method, path) in enumerate(
            [
                ("members.json", "POST", "/enter"),
                ("members.json", "GET", "/opaque"),
                ("stock.json", "GET", "/items"),
                ("members.json", "GET", "/offers"),
                ("members.json", "POST", "/toggle"),
            ]
        ):
            yield dict(
                _source=dict(
                    fields=dict(log_env="test"),
                    service=dict(name=service),
                    url=dict(path=path),
                    http=dict(request=dict(method=method)),
                    event=dict(sequence=i, type=["end" if i == 4 else "change"], outcome="success"),
                    business=dict(
                        invoiceId=subject,
                        phase=stages[i],
                        amount_minor=110 if subject.endswith("1") else 240,
                        currency="EUR",
                    ),
                )
            )


def test_evidence_cross_service_replay_is_offline(evidence_setup):
    import json
    from app.qa_agent.business.snapshot_events import snapshots

    (run, _, _, calls, _, _, _), src, data = evidence_setup
    events = snapshots(list(reversed(list(_trace_rows()))), "test")
    data["events"] = [e.model_dump() for e in events]
    src.write_text(json.dumps(data))
    q = "请复盘invoice.phase从new到refunded"
    result = run(q)
    assert result["report"]["release_verdict"] == "GO", result["report"].get("sub_goal_results")
    assert "金额与币种" in str(result["report"]) and "private-" not in str(result)
    assert not result["report"].get("learning")
    segment = run("请复盘invoice.phase从reserved到shipped")
    assert segment["report"]["release_verdict"] == "GO"
    assert len(segment["session"]["planning_provenance"]["business_binding"]["steps"]) == 3
    data["events"][1]["amount_minor"] += 1
    src.write_text(json.dumps(data))
    assert run(q)["report"]["release_verdict"] == "NEEDS_INFO"
    assert not calls


@pytest.mark.parametrize("fault", ["gap", "amount", "outcome", "continuity", "currency", "route", "final", "duplicate"])
def test_evidence_bad_cases_do_not_vote(fault):
    from app.qa_agent.business.snapshot_events import snapshots
    from app.qa_agent.business.process_graph import machines

    events = snapshots(_trace_rows(), "test")
    known = {e.route for e in events}
    bad = events[2]
    if fault == "duplicate":
        events.append(bad)
    else:
        key, value = {
            "gap": ("step", 6),
            "amount": ("amount_minor", 0),
            "outcome": ("code", 409),
            "continuity": ("before", "another"),
            "currency": ("currency", "GBP"),
            "route": ("path", "/unknown"),
            "final": ("final", True),
        }[fault]
        setattr(bad, key, value)
    paths, rejected = machines(events, known)
    assert rejected == 1 and len(paths) == 1 and not paths[0]["confirmed"] and paths[0]["support"] == 1


def test_evidence_conflicting_outcomes_and_ambiguous_dimensions():
    from app.qa_agent.business.snapshot_events import snapshots
    from app.qa_agent.business.process_graph import machines

    rows = list(_trace_rows())
    events = snapshots(rows, "test")
    branch = [e.model_copy(update={"case": "another"}) for e in events[:4]]
    branch[-1].after = "settled"
    paths, rejected = machines(events + branch, {e.route for e in events})
    assert not rejected and len(paths) == 2 and all(p["conflict"] and not p["confirmed"] for p in paths)
    with pytest.raises(ValueError):
        snapshots(rows, "other")
    for row in rows:
        row["_source"]["business"]["alsoChanges"] = row["_source"]["event"]["sequence"]
    with pytest.raises(ValueError):
        snapshots(rows, "test")


def test_evidence_spring_hints_follow_local_calls_and_skip_ambiguous_routes(tmp_path):
    import zipfile
    from app.qa_agent.business.source_evidence import extract

    p = tmp_path / "services.zip"
    with zipfile.ZipFile(p, "w") as archive:
        archive.writestr("Stage.java", "/** 单据的审核阶段。 */ public enum Stage { Ready(1), Busy(2); }")
        archive.writestr(
            "Api.java",
            """
        @RequestMapping("/shop") public class Api {
        @PublicAccess @GetMapping("/item") public Result find() {
            Stage current = manager.get();
            return new Result<>(current);
        }
        @PostMapping("/buy") public Result buy() { return manager.create(); }
        // @GetMapping("/ignored") public Result ignored() { }
        @GetMapping("/repeat") public Result one(){return null;}
        @GetMapping("/repeat") public Result two(){return null;}
        }
        """,
        )
        archive.writestr(
            "../Manager.java",
            """
        class Manager {
          public Stage get() { return stockService.read(); }
          public Stage create() { return save(); }
          private Stage save() { stockService.write("sensitive"); return Stage.Ready; }
        }""",
        )
    hints = extract(p, "shop")
    assert len(hints) == 2 and not (tmp_path.parent / "Manager.java").exists()
    assert hints[0].meaning == "审核阶段"
    assert hints[0].domain == ["Ready", "Busy"] and hints[0].markers == ["PublicAccess"]
    assert hints[1].outcomes == ["Stage.Ready"] and hints[0].stores == hints[1].stores == ["StockService"]
    assert "sensitive" not in str(hints)


def test_evidence_unknown_envelopes_must_be_unique_complete_and_typed():
    from app.qa_agent.business.journey_runner import Stop, require
    from app.qa_agent.business.readback import _shape, _same

    rows, pattern = _shape({"code": 0, "batchRows": [{"key": 2}], "total": 1}, "", require)
    assert rows == [{"key": 2}] and "batchRows" not in pattern
    assert not _same({"nested": [1]}, {"nested": [True]})
    for value, expected in [
        ({"code": 0, "detail": "ready"}, "object"),
        ({"code": 0, "items": [], "total": 0, "detail": "extra"}, ""),
        ({"code": 0, "items": [1], "total": 1, "pages": 0}, ""),
        ({"code": 0, "records": [], "total": True}, ""),
        ({"code": 0, "records": [], "total": 0, "more": {}}, ""),
        ({"code": 0, "secret": {"id": "private"}}, ""),
        ({"status": 200, "msg": "complete"}, ""),
    ]:
        with pytest.raises(Stop):
            _shape(value, expected, require)


def test_evidence_read_only_onboarding_without_any_write_or_membership(evidence_setup, tmp_path):
    import json

    (run, _, _, calls, _, sessions, _), _, _ = evidence_setup
    file = tmp_path / "policy.json"
    [policy] = json.loads(file.read_text())
    policy.pop("flows")
    policy.pop("witnesses")
    file.write_text(json.dumps([policy]))
    first = run("请只读核对可用性")
    assert first["report"]["release_verdict"] == "GO"
    assert "saved" not in calls and "toggle" not in calls and calls.count("profile") == 4 and not sessions
    count = len(calls)
    assert run("请跨服务添加商品清单并回滚")["report"]["release_verdict"] == "NEEDS_INFO"
    assert len(calls) == count


def test_feedback_suspends_rechecks_and_rebinds_without_rewriting_failed_verdict(evidence_setup, workspace):
    (run, _, _, calls, _, sessions, fault), _, _ = evidence_setup
    q = "请只读核对审核阶段"
    for _ in range(2):
        assert run(q)["report"]["release_verdict"] == "GO"
    from sqlalchemy import select
    from app.qa_agent.business.journeys import Signal
    from app.qa_agent.business.discovery import describe_evidence
    from app.qa_agent.business.registry import resolve

    db, scope, *_ = workspace
    for old in db.scalars(select(Signal).filter_by(project_id=scope.project_id, item_type="journey")):
        old.payload_json = {k: v for k, v in old.payload_json.items() if k != "feedback_scope"}
    db.commit()
    fault.add("holder")
    drift = run(q)
    assert describe_evidence(db, scope, resolve(db, scope))["corrections"][0]["suspended"]
    assert drift["report"]["release_verdict"] == "NO_GO"
    for _ in range(2):
        probe = run(q)["report"]
        assert probe["release_verdict"] == "NEEDS_INFO"
        assert "独立复验" in str(probe)
    assert "已校正响应结构" in str(probe)
    result = run(q)["report"]
    assert result["release_verdict"] == "GO" and "复用已学结构" in str(result)
    assert "data · str" in str(result)
    assert describe_evidence(db, scope, resolve(db, scope))["corrections"][0]["revision"] == 1
    assert drift["report"]["release_verdict"] == "NO_GO" and not sessions
    assert calls.count("opaque") == 32


def test_feedback_repeated_fault_and_recovery(evidence_setup):
    (run, _, _, calls, _, _, fault), _, _ = evidence_setup
    q = "请只读核对审核阶段"
    fault.add("negative")
    for n in (2, 2, 4):
        calls.clear()
        failed = run(q)["report"]
        assert failed["release_verdict"] == "NEEDS_INFO" and "业务状态 -1" in str(failed)
        assert calls.count("profile") == n
    fault.clear()
    for n in (4, 4, 2):
        calls.clear()
        assert run(q)["report"]["release_verdict"] == "GO"
        assert calls.count("profile") == n


def test_feedback_rejects_semantic_drift_and_incomplete_repairs():
    from app.qa_agent.business.corrections import reduce_history

    old = ["one · detail · int"]
    base = [dict(status="PASS", patterns=old)] * 2 + [dict(status="FAIL", envelope_drift=True)]
    probe = dict(status="BLOCKED", recheck=["one · data · int"])
    for more in (
        [dict(status="BLOCKED", recheck=["one · data · str"])] * 2,
        [probe, dict(status="BLOCKED"), probe],
        [probe, dict(status="FAIL", recheck=probe["recheck"])],
        [probe, dict(status="BLOCKED", recheck=old)],
    ):
        state = reduce_history(base + more)
        assert state["previous"] == old and not state["patterns"] and not state["revision"]


@pytest.mark.parametrize(
    ("case", "phase"),
    [
        ("stock", "rejected-stock"),
        ("balance", "rejected-balance"),
        ("interrupt", "rolled-back"),
        ("refund", "refunded"),
        ("duplicate", "refunded"),
        ("compensate", "compensated"),
    ],
)
def test_book_verifies_sql_commits_rollbacks_and_idempotence(case, phase):
    from app.qa_agent.business.transaction_book import run_book

    result = run_book(dict(sandbox=case, reads=2, label="订单", key="local"), lambda: False)
    proof = result["business_result"]
    assert result["teardown_verified"] and result["outcome"] == "PASS"
    assert phase in proof["journey"]["book"] and proof["requests"] == 0
    assert "重放后账本" in str(proof["checks"])


def test_book_detects_corruption_and_cancellation(monkeypatch):
    from app.qa_agent.business import transaction_book as book

    original = book._reverse

    def damaged(db, price, end):
        ok = original(db, price, end)
        with db:
            db.execute("UPDATE wallet SET amount=amount+1 WHERE id='control'")
        return ok

    monkeypatch.setattr(book, "_reverse", damaged)
    plan = dict(sandbox="refund", reads=0, label="订单", key="local")
    assert book.run_book(plan, lambda: False)["outcome"] == "FAIL"
    assert book.run_book(plan, lambda: True)["outcome"] == "BLOCKED"


def test_book_requires_scope_and_reuses_verified_runs_without_network(evidence_setup, tmp_path):
    import json

    (run, _, _, calls, _, _, _), src, data = evidence_setup
    q = "请在交易沙箱验证toggle发放失败后补偿"
    assert run(q)["report"]["release_verdict"] == "NEEDS_INFO"
    config = tmp_path / "policy.json"
    [policy] = json.loads(config.read_text())
    policy["discovery"]["sandbox"] = True
    config.write_text(json.dumps([policy]))
    for path in ("/offers", "/price", "/toggle"):
        data["hints"].append(
            dict(
                service="members.json",
                path=path,
                method="POST" if path == "/toggle" else "GET",
                handler="handle",
                stores=["StockService"],
                outcomes=["Stock.None"] if path == "/toggle" else [],
            )
        )
    src.write_text(json.dumps(data))
    for _ in range(3):
        first = run(q)
        assert first["report"]["release_verdict"] == "GO", first["session"]["sub_goals"][0].get("block_reason")
    assert "重放后账本" in str(first["report"]) and "复核历史状态转换顺序一致" in str(first["report"])
    assert run(q + "并真实支付")["report"]["release_verdict"] == "NEEDS_INFO"
    assert not calls


def _log_config(tmp_path):
    import json
    from app.qa_agent.business.journeys import Policy

    [raw] = json.loads((tmp_path / "policy.json").read_text())
    raw["discovery"]["streams"] = {
        "members.json": dict(
            index="stage-*",
            environment="qa",
            cache=str(tmp_path / "logs.db"),
            endpoint="https://logs.example.test",
            key_env="QA_LOG_KEY_TEST",
        )
    }
    return Policy.model_validate(raw)


def test_log_projection_matches_only_exact_trace_scope_and_time(evidence_setup, tmp_path):
    import time
    from datetime import datetime, UTC
    from app.qa_agent.business.discover_reader import ingest_rows
    from app.qa_agent.business.live_logs import match, namespace, correlation

    grant = _log_config(tmp_path)
    service = "members.json"
    trace = "abc12345xyz"
    row = [datetime.now(UTC).isoformat(), "qa", trace, "GET /opaque StateException private-value"]
    fact = dict(
        stream=service,
        namespace=namespace(grant, service),
        at=int(time.time()),
        correlation=correlation(grant, service, "GET", "/opaque", trace),
    )
    assert not match(grant, fact)
    assert ingest_rows(grant, service, [row, row]) == 1
    assert ingest_rows(grant, service, [row]) == 0
    assert match(grant, fact) == ["StateException"]
    assert not match(grant, dict(fact, at=fact["at"] - 600))
    assert not match(grant, dict(fact, correlation=correlation(grant, service, "POST", "/opaque", trace)))
    assert not match(grant, dict(fact, correlation=correlation(grant, service, "GET", "/offers", trace)))
    assert (
        ingest_rows(
            grant, service, [[row[0], "prod", "anothertrace", row[3]], row[:3] + ["GET /opaque /offers OtherException"]]
        )
        == 0
    )
    grant.project_id += 1
    assert not match(grant, fact)
    stored = (tmp_path / "logs.db").read_bytes()
    assert trace.encode() not in stored and b"private-value" not in stored


def test_log_search_filters_environment_and_rejects_partial_pages(evidence_setup, tmp_path, monkeypatch):
    import httpx
    import json
    from datetime import UTC, datetime
    from app.qa_agent.business.live_logs import collect

    cfg = _log_config(tmp_path)
    monkeypatch.setenv("QA_LOG_KEY_TEST", "test-reader")
    source = {
        "fields": {"log_env": "qa"},
        "traceId": "abcdefgh1234",
        "@timestamp": datetime.now(UTC).isoformat(),
        "url": {"path": "/offers"},
        "http": {"request": {"method": "GET"}},
        "error": {"type": "QuotaException"},
    }
    hit = {"_source": source, "_index": "stage-2024"}
    hits = [hit, dict(hit, _index="other"), dict(hit, _source=dict(source, fields={"log_env": "other"}))]
    payload = {
        "timed_out": False,
        "_shards": {"failed": 0},
        "hits": {"total": {"value": 3, "relation": "eq"}, "hits": hits},
    }

    def transport(request):
        assert request.url.path == "/stage-*/_search" and request.method == "POST"
        body = json.loads(request.content)
        assert "msg" not in body["_source"] and body["query"]["bool"]["filter"][0] == {"term": {"fields.log_env": "qa"}}
        return httpx.Response(200, json=payload)

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        assert collect(client, cfg, "members.json", 0, 1) == 1
        payload["hits"]["total"]["relation"] = "gte"
        with pytest.raises(ValueError):
            collect(client, cfg, "members.json", 0, 1)


def test_log_driven_retry_needs_exact_previous_trace(discovered_journeys, tmp_path):
    import json
    from datetime import UTC, datetime
    from app.qa_agent.business.discover_reader import ingest_rows
    from app.qa_agent.business.journeys import Policy

    run, _, _, calls, _, sessions, _ = discovered_journeys
    file = tmp_path / "policy.json"
    [raw] = json.loads(file.read_text())
    raw["discovery"] = dict(
        streams={"members.json": dict(index="stage-*", environment="qa", cache=str(tmp_path / "log.db"))}
    )
    file.write_text(json.dumps([raw]))
    grant = Policy.model_validate(raw)
    request = "请跨服务只读查询笔记收藏，预期业务成功"
    for _ in range(2):
        result = run(request)["report"]
        assert result["release_verdict"] == "NO_GO" and "testTrace0001" not in str(result)
    require_log = "请结合失败日志只读复查笔记收藏，预期业务成功"
    count = len(calls)

    def feed(trace):
        return ingest_rows(
            grant, "members.json", [[datetime.now(UTC).isoformat(), "qa", trace, "POST /saved_note LookupException"]]
        )

    assert feed("testTrace0002") == 1
    assert run(require_log)["report"]["release_verdict"] == "NEEDS_INFO" and len(calls) == count
    assert feed("testTrace0001") == 1
    retry = run(require_log)
    assert retry["report"]["release_verdict"] == "NO_GO"
    assert "身份对照" in str(retry["report"]) or "独立复查" in str(retry["report"])
    assert "LookupException" in str(retry["session"]["planning_provenance"]["business_binding"]["steps"])
    assert not sessions
