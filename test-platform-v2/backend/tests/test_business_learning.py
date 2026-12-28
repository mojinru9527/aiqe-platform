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
                {"path": "object_no", "type": "string"}, {"path": "card_id", "type": "string"},
                {"path": "units", "type": "integer"}, {"path": "closed_at", "format": "date-time"},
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
    args = dict(root="/objects/{object_no}", text="恢复额度必须一次且在45秒内", document_ids=[],
                title="额度验收", label="凭证号", aliases=["归还检查"], prefix="L-", use_model=True)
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
    for change in ({"checks": []}, {"links": [{**link, "main": "invented"}]},
                   {"links": [{**link, "field": "event_id"}]}, {"links": [link, {**link, "main": "object_no"}]}):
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
    reconcile_version_defect_ledger(db, **args, version_id=scope.version_id, current_findings=[],
                                    verified_passed_fingerprints=[fp])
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
    create = lambda text, **options: create_custom_knowledge_rule(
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
    assert [item["id"] for item in effective_catalog(db, **args, environment="test")
            if item["title"] == "取消订单时限"] == [new["id"]]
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
    for wrong in (original, replace(target, project_id=2), replace(target, pack_slug="other"),
                  replace(target, environment="prod"), replace(target, version_id=None)):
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
                {"path": "id", "type": "string"}, {"path": "status", "description": "状态", "type": "string"},
                {"path": "declared", **main["declared"]},
            ],
        },
        "/lines": {
            "fields": [
                {"path": "items[].id", "type": "string"}, {"path": "items[].accepted", **related["accepted"]},
                {"path": "items[].latency", **numeric},
            ],
        },
    }
    draft, notes = _build(apis, "/note", clause, "签收", ["复核"], "单据", "", [])
    assert draft["applies"] == {"status": "READY"}
    assert len(draft["checks"]) == 1 and draft["checks"][0]["field"] == "accepted"
    assert draft["checks"][0]["reference"] == "main.declared"
    assert any("latency" in note for note in notes)
