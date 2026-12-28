"""Independent counterexamples for scoped joins, event identity, clocks, and replay."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import ValidationError

from app.qa_agent.business.contracts import Definition, FrozenPlan
from app.qa_agent.business.evaluate import evaluate
from app.qa_agent.business.observations import Collector, replay_reader
from app.qa_agent.schema import ProjectPackConfig

BASE = datetime(2026, 1, 2, 8, tzinfo=UTC)


def at(seconds):
    return (BASE + timedelta(seconds=seconds)).isoformat()


def definition(seconds=45):
    return {
        "rule_key": "cancel",
        "title": "取消订单后核对库存与积分",
        "aliases": ["取消订单", "核对退回"],
        "subject_label": "订单号",
        "subject_prefix": "QY-",
        "identity": "order_no",
        "applies": {"state": "CANCELLED"},
        "sources": [
            {"name": "order", "path": "/api/orders/{number}", "bindings": {"number": "$subject"}},
            {
                "name": "stock",
                "path": "/api/stock/{sku}",
                "bindings": {"sku": "order.sku"},
                "joins": {"source_order": "order.order_no", "sku": "order.sku"},
            },
            {
                "name": "ledger",
                "path": "/api/ledger/{member}",
                "bindings": {"member": "order.account_id"},
                "rows": "entries",
                "collection": True,
                "event_id": "id",
                "watermark": "as_of",
                "joins": {"source_order": "order.order_no", "account_id": "order.account_id"},
                "filters": {"event": "REVERSED"},
            },
        ],
        "checks": [
            {
                "id": "qty",
                "label": "库存回补",
                "source": "stock",
                "kind": "eq",
                "field": "released",
                "reference": "order.quantity",
            },
            {"id": "once", "label": "唯一退回", "source": "ledger", "kind": "event_count", "expected": 1},
            {
                "id": "points",
                "label": "完整退回",
                "source": "ledger",
                "kind": "sum",
                "field": "points",
                "reference": "order.redeemed",
            },
            {
                "id": "deadline",
                "label": "及时退回",
                "source": "ledger",
                "kind": "elapsed_lte",
                "field": "at",
                "reference": "order.cancelled_at",
                "seconds": seconds,
            },
        ],
    }


def sample():
    event = {
        "id": "e1",
        "source_order": "QY-731",
        "account_id": "M-52",
        "event": "REVERSED",
        "at": at(31),
        "points": 37,
    }
    return {
        "/api/orders/QY-731": {
            "order_no": "QY-731",
            "account_id": "M-52",
            "sku": "LT-8",
            "state": "CANCELLED",
            "quantity": 2,
            "redeemed": 37,
            "cancelled_at": at(0),
            "password": "never-collect",
        },
        "/api/stock/LT-8": {"source_order": "QY-731", "sku": "LT-8", "released": 2},
        "/api/ledger/M-52": {"entries": [{**event, "id": "e0", "source_order": "QY-713"}, event], "as_of": at(400)},
    }


def frozen(rule=None):
    return FrozenPlan(
        project_id=1,
        pack_slug="store",
        definition=Definition.model_validate(rule or definition()),
        subject="QY-731",
        origin="reviewed",
        revision="rev1",
        graph=[{"id": 1}],
        binding_digest="abc",
    )


def execute(payload=None, rule=None, handler=None):
    plan = frozen(rule)
    pack = ProjectPackConfig(
        slug=plan.pack_slug,
        display_name="测试",
        environments={"test": {"name": "test", "api_url": "https://shop.example.test/api"}},
    )

    def respond(request):
        assert request.method == "GET"
        return httpx.Response(200, json=(payload or sample())[request.url.path])

    transport = httpx.MockTransport(handler or respond)
    return evaluate(plan, Collector(pack, plan, factory=lambda _: httpx.Client(transport=transport)))


def status(result):
    return {c["id"]: c["status"] for c in result["checks"]}


@pytest.mark.parametrize(
    "variant,expected,check",
    [
        ("good", "PASS", "points"),
        ("boundary", "PASS", "deadline"),
        ("late", "FAIL", "deadline"),
        ("double", "FAIL", "once"),
        ("zero", "FAIL", "points"),
        ("none", "FAIL", "once"),
        ("less", "FAIL", "points"),
        ("stock", "FAIL", "qty"),
        ("wrong", "BLOCKED", "subject"),
        ("no_key", "BLOCKED", "once"),
        ("naive", "BLOCKED", "deadline"),
        ("early", "BLOCKED", "deadline"),
        ("conflict", "BLOCKED", "points"),
        ("same_delivery", "PASS", "once"),
        ("reorder", "PASS", "points"),
        ("boolean", "BLOCKED", "points"),
        ("truncated", "BLOCKED", "once"),
        ("partial", "BLOCKED", "points"),
    ],
)
def test_verdict_tracks_real_values_and_missing_obligations(variant, expected, check):
    payload = sample()
    ledger = payload["/api/ledger/M-52"]
    rows = ledger["entries"]
    event = rows[-1]
    if variant == "boundary":
        event.update(at=at(45))
    if variant == "late":
        event.update(at=at(46))
    if variant == "double":
        rows.append({**event, "id": "e2", "at": at(77)})
    if variant == "same_delivery":
        rows.append(dict(event))
    if variant == "conflict":
        rows.append({**event, "points": 1})
    if variant == "none":
        rows.pop()
    if variant == "reorder":
        rows.reverse()
        rows[1]["id"] = "unrelated"
    if variant == "zero":
        event["points"] = 0
    if variant == "less":
        event["points"] = 36
    if variant == "boolean":
        event["points"] = True
    if variant == "stock":
        payload["/api/stock/LT-8"]["released"] = 1
    if variant == "wrong":
        payload["/api/orders/QY-731"]["order_no"] = "QY-713"
    if variant == "no_key":
        del event["account_id"]
    if variant == "naive":
        event["at"] = "2026-01-02T08:00:30"
    if variant == "early":
        ledger["as_of"] = at(35)
    if variant == "truncated":
        ledger["truncated"] = True
    if variant == "partial":
        ledger["has_more"] = True
    result = execute(payload)
    assert result["outcome"] == expected and status(result)[check] == expected, result["checks"]
    if variant == "double":
        item = next(c for c in result["checks"] if c["id"] == "points")
        assert (item["expected"], item["actual"], item["excluded"]) == (37, 74, 1)
        assert item["event_ids"] == ["e1", "e2"]
    assert "never-collect" not in str(result)
    assert evaluate(frozen(), replay_reader(result["snapshots"]))["outcome"] == expected


def test_quantity_alone_cannot_prove_event_count():
    rule = definition()
    rule["checks"].append(
        {"id": "release_once", "label": "仅一次", "source": "stock", "kind": "event_count", "expected": 1}
    )
    result = execute(rule=rule)
    assert status(result)["qty"] == "PASS" and status(result)["release_once"] == "BLOCKED"
    assert result["outcome"] == "BLOCKED"


def test_collections_cursor_and_composite_second_hop():
    rule = definition()
    rule["sources"].insert(
        2,
        {
            "name": "debit",
            "path": "/api/debits/{number}",
            "bindings": {"number": "$subject"},
            "joins": {"order_id": "order.order_no", "member": "order.account_id"},
        },
    )
    ledger = rule["sources"][-1]
    ledger.update(cursor_param="cursor", next_cursor="next", total="total")
    del ledger["joins"]["source_order"]
    ledger["joins"]["debit_ref"] = "debit.id"
    data = sample()
    data["/api/debits/QY-731"] = {"order_id": "QY-731", "member": "M-52", "id": "T-7"}
    entries = data["/api/ledger/M-52"]["entries"]
    for row in entries:
        row["debit_ref"] = "T-7" if row.pop("source_order") == "QY-731" else "T-8"
    mode = "ok"

    def handle(req):
        if "/ledger/" not in req.url.path:
            return httpx.Response(200, json=data[req.url.path])
        idx = int(req.url.params.get("cursor", 0))
        return httpx.Response(
            200,
            json={
                "next": "1" if idx == 0 or mode == "loop" else None,
                "total": 3 if mode == "total" else 2,
                "as_of": at(450 if idx == 1 and mode == "drift" else 400),
                "entries": [entries[idx]],
            },
        )

    assert execute(rule=rule, handler=handle)["outcome"] == "PASS"
    for mode in ("drift", "loop", "total"):
        assert execute(rule=rule, handler=handle)["outcome"] == "BLOCKED"
    mode = "ok"
    data["/api/debits/QY-731"]["member"] = "other"
    assert execute(rule=rule, handler=handle)["outcome"] == "BLOCKED"


def test_each_line_is_independent_and_no_netting():
    rule = definition()
    rule.update(lines="items", line_key="key")
    stock = rule["sources"][1]
    stock.update(
        bindings={"sku": "line.sku"},
        joins={"source_order": "order.order_no", "sku": "line.sku", "line_key": "line.key"},
    )
    rule["checks"][0].update(reference="line.count")
    data = sample()
    data["/api/orders/QY-731"]["items"] = [
        {"key": "a", "count": 2, "sku": "LT-8"},
        {"key": "b", "count": 4, "sku": "LT-9"},
    ]
    data["/api/stock/LT-8"].update(line_key="a", released=3)
    data["/api/stock/LT-9"] = {"source_order": "QY-731", "line_key": "b", "sku": "LT-9", "released": 3}
    result = execute(data, rule=rule)
    assert status(result)["qty-a"] == status(result)["qty-b"] == "FAIL"
    data["/api/stock/LT-9"]["released"] = 4
    data["/api/stock/LT-8"]["released"] = 2
    assert execute(data, rule=rule)["outcome"] == "PASS"
    from app.qa_agent.business.findings import _obligation

    original = _obligation(rule, {"id": "qty-a"})
    changed = {**rule, "checks": [{**rule["checks"][0], "field": "planned"}]}
    assert _obligation(changed, {"id": "qty-a"}) != original
    data["/api/orders/QY-731"]["items"][1]["key"] = "a"
    assert execute(data, rule=rule)["outcome"] == "BLOCKED"
    for first, second in [(1, "1"), (True, "b"), ("", "b")]:
        for item, key in zip(data["/api/orders/QY-731"]["items"], (first, second)):
            item["key"] = key
        assert execute(data, rule=rule)["outcome"] == "BLOCKED"


def test_time_window_revision_changes_only_impacted_assertion():
    data = sample()
    data["/api/ledger/M-52"]["entries"][-1]["at"] = at(59)
    before = execute(data, definition(120))
    copy = deepcopy(before)
    after = evaluate(frozen(), replay_reader(before["snapshots"]))
    assert before == copy and before["outcome"] == "PASS" and after["outcome"] == "FAIL"
    assert [key for key in status(after) if status(after)[key] != status(before)[key]] == ["deadline"]


@pytest.mark.parametrize("invalid", ["unbound", "self", "network", "secret", "exec"])
def test_untrusted_definitions_are_rejected(invalid):
    data = definition()
    if invalid == "unbound":
        data["sources"][1]["joins"] = {}
    elif invalid == "self":
        data["checks"][0]["reference"] = "stock.released"
    elif invalid == "network":
        data["sources"][1]["path"] = "https://other.example.org"
    elif invalid == "secret":
        data["checks"][0]["field"] = "password"
    else:
        data["sources"][1]["script"] = "run()"
    with pytest.raises(ValidationError):
        Definition.model_validate(data)


@pytest.fixture
def workspace(db_session, monkeypatch, tmp_path):
    from app.qa_agent import governance_store, service
    from app.qa_agent.engine.knowledge_scope import KnowledgeScope
    from app.qa_agent.engine.runtime import AgentRuntime

    monkeypatch.setenv("QA_AGENT_ARTIFACTS_DIR", str(tmp_path))
    db = db_session
    payload = sample()
    traffic = []

    def factory(_):
        def answer(request):
            traffic.append(str(request.url))
            path = request.url.path
            return httpx.Response(200, json=payload.get(path, {}))

        return httpx.Client(transport=httpx.MockTransport(answer))

    operations = [
        {
            "path": src["path"],
            "method": "GET",
            "summary": src["name"],
            "params": [{"name": key, "in": "path", "required": True} for key in src["bindings"]],
        }
        for src in definition()["sources"]
    ]
    # Sparse specs: a typed catalog makes literal selection unambiguous.
    operations[0]["fields"] = [
        {"path": "order_no", "type": "string"},
        {"path": "quantity", "type": "integer", "description": "商品数量"},
    ]
    service.upsert_pack(
        db,
        1,
        1,
        slug="shop",
        display_name="零售",
        environments={"test": {"name": "test", "api_url": "https://shop.example.test/api"}},
        sources={"api_catalog": operations},
    )
    version = governance_store.create_release_version(
        db, project_id=1, version_code="1", title="release", pack_slug="shop"
    )
    scope = KnowledgeScope(1, "shop", version["id"])
    runtime = AgentRuntime()

    def run(text, **extra):
        result = runtime.start_run(
            db,
            project_id=1,
            pack_slug="shop",
            instruction=text,
            user_id=3,
            version_id=version["id"],
            sync_mode=True,
            http_client_factory=factory,
            **extra,
        )
        return runtime.get_run_snapshot(db, project_id=1, run_id=result["run_id"])

    return db, scope, run, payload, traffic, runtime, factory


def test_end_to_end_publish_revoke_and_recompute(workspace):
    from app.core.exceptions import APIException
    from app.models.knowledge import KnowledgeRelation
    from app.qa_agent.business.execution import recompute
    from app.qa_agent.business.registry import impact, propose, review

    db, scope, run, payload, traffic, *_ = workspace
    payload["/api/ledger/M-52"]["entries"][-1]["at"] = at(59)
    phrase = "核对退回 QY-731"
    initial = propose(db, scope, Definition.model_validate(definition(120)), actor="qa")
    assert propose(db, scope, Definition.model_validate(definition(120)), actor="qa").id == initial.id
    pending = run(phrase)
    assert pending["report"]["release_verdict"] != "GO"
    assert not traffic
    first = review(db, scope, initial.id, action="approve", actor="lead")
    positive = run(phrase)
    assert positive["report"]["release_verdict"] == "GO", positive["report"]["sub_goal_results"]
    assert len(traffic) == 3
    assert positive["session"]["planning_provenance"]["business_binding"]["edge_ids"] == first.graph["edge_ids"]
    rid = positive["run_id"]
    assert impact(db, scope, "cancel")["run_ids"] == [rid]
    correction = propose(db, scope, Definition.model_validate(definition(45)), actor="qa", parent_id=initial.id)
    replacement = review(db, scope, correction.id, action="approve", actor="lead")
    failures = run(phrase)
    assert failures["report"]["release_verdict"] == "NO_GO"
    assert recompute(db, 1, rid, use_current=False)["result"]["outcome"] == "PASS"
    recomputed = recompute(db, 1, rid, use_current=True)
    assert recomputed["result"]["outcome"] == "FAIL" and recomputed["changed"] == ["deadline"]
    assert len(traffic) == 6
    assert first.graph["source_id"] not in scope.sources(db)
    assert replacement.graph["source_id"] in scope.sources(db)
    edge = db.get(KnowledgeRelation, replacement.graph["edge_ids"][-1])
    edge.review_status = "rejected"
    db.commit()
    assert replacement.graph["source_id"] not in scope.sources(db)
    assert not scope.graph(db, scope.sources(db))
    assert run(phrase)["report"]["release_verdict"] == "NEEDS_INFO"
    assert len(traffic) == 6
    rollback = review(db, scope, initial.id, action="rollback", actor="lead")
    assert rollback.id != initial.id and rollback.provenance["rollback_from"] == initial.id
    assert run(phrase)["report"]["release_verdict"] == "GO"
    review(db, scope, rollback.id, action="revoke", actor="lead")
    assert run(phrase)["report"]["release_verdict"] != "GO"
    with pytest.raises(APIException):
        recompute(db, 1, rid, use_current=True)
    assert recompute(db, 1, rid, use_current=False)["result"]["outcome"] == "PASS"


def test_request_quantity_2_3_2_and_missing_metadata(workspace):
    from app.models.qa_governance import QaDefectLedger

    db, scope, run, payload, traffic, *_ = workspace
    prompt = "请只读核验自提订单 QY-731 的订单详情，商品数量是否为 2 件？只核对件数，给出实际数量和结论。"
    for amount, expected in [(2, "GO"), (3, "NO_GO"), (2, "GO")]:
        payload["/api/orders/QY-731"]["quantity"] = amount
        snap = run(prompt)
        assert snap["report"]["release_verdict"] == expected, snap["report"]["sub_goal_results"]
        value = snap["report"]["sub_goal_results"][0]["evidence"]["business_result"]["checks"][-1]
        assert (value["expected"], value["actual"], value["expected_from"]) == (2, amount, "instruction")
    direct = (
        "请直接调用现有的只读订单详情接口核验自提订单 QY-731，不使用脚本或沙箱。"
        "商品数量是否为 2 件？只核对件数，给出实际数量和结论。"
    )
    assert run(direct)["report"]["release_verdict"] == "GO"
    assert db.query(QaDefectLedger).count() == 0
    assert run(prompt + "还要核对会员和 H5")["report"]["release_verdict"] != "GO"
    payload["/api/orders/QY-731"]["order_no"] = "other"
    assert run(prompt)["report"]["release_verdict"] == "NEEDS_INFO"
    del payload["/api/orders/QY-731"]["quantity"]
    assert run(prompt)["report"]["release_verdict"] == "NEEDS_INFO"


def test_missing_subject_disambiguation_followup_and_coverage(workspace):
    from app.qa_agent.business.registry import propose, review

    db, scope, run, payload, traffic, rt, factory = workspace
    first = propose(db, scope, Definition.model_validate(definition()), actor="qa")
    review(db, scope, first.id, action="approve", actor="lead")
    start = run("请核对退回")
    assert start["status"] == "AWAITING_CLARIFICATION"
    assert not traffic
    confirmed = rt.intervene(
        db,
        project_id=1,
        user_id=3,
        run_id=start["run_id"],
        action="clarify",
        payload={"answers": {"business_subject": "QY-731"}},
        sync_mode=True,
        http_client_factory=factory,
    )
    assert confirmed["report"]["release_verdict"] == "GO", confirmed
    follow = run("那单再核对退回", parent_run_id=start["run_id"])
    assert follow["report"]["release_verdict"] == "GO"
    assert run("核对退回 QY-731 和 H5")["report"]["release_verdict"] == "NEEDS_INFO"
    duplicate = definition()
    duplicate.update(rule_key="another", title="另一类退回")
    second = propose(db, scope, Definition.model_validate(duplicate), actor="qa")
    review(db, scope, second.id, action="approve", actor="lead")
    ambiguous = run("核对退回 QY-731")
    assert ambiguous["status"] == "AWAITING_CLARIFICATION"
    assert set(ambiguous["session"]["clarifications"][0]["options"]) == {"cancel", "another"}


def test_replay_uses_frozen_expectations_and_rejects_tampering(workspace):
    import yaml
    from app.core.exceptions import APIException
    from app.qa_agent import service
    from app.qa_agent.runner import DeclarativeScenarioRunner

    db, scope, run, payload, traffic, rt, factory = workspace
    prompt = "请只读核验自提订单 QY-731 的订单详情，商品数量是否为 2 件？只核对件数，给出实际数量和结论。"
    snap = run(prompt)
    assert snap["can_crystallize"]
    saved = rt.crystallize_run(db, project_id=1, user_id=3, run_id=snap["run_id"], suite_id="two", promote_to_pack=True)
    spec = yaml.safe_load(saved["yaml_spec"])
    step = spec["steps"][0]
    assert any(
        a["kind"] == "json_path_eq" and a["path"] == "quantity" and a["expected"] == 2 for a in step["assertions"]
    )
    subject = payload["/api/orders/QY-731"]
    runner = DeclarativeScenarioRunner(http_client_factory=factory)
    for actual, expected in [(2, "PASS"), (3, "FAIL"), (2, "PASS"), (None, "BLOCKED")]:
        subject["quantity"] = actual
        result = service.launch_suite_run(
            db, project_id=1, user_id=3, pack_slug=scope.pack_slug, suite_id="two", runner=runner
        )
        assert result["outcome"] == expected, (result["summary"], result["cases"])
    step["assertions"][-1]["expected"] = 3
    with pytest.raises(APIException, match="被修改"):
        service.save_suite_to_pack(db, 1, 3, "shop", yaml.safe_dump(spec))


def test_replaced_program_blocks_stale_suite_and_classifies_dependencies(workspace):
    from app.qa_agent import service
    from app.qa_agent.business.registry import impact, propose, review
    from app.qa_agent.runner import DeclarativeScenarioRunner

    db, scope, run, payload, traffic, rt, factory = workspace
    row = propose(db, scope, Definition.model_validate(definition()), actor="review")
    review(db, scope, row.id, action="approve", actor="qa")
    snap = run("核对退回 QY-731")
    assert snap["can_crystallize"]
    rt.crystallize_run(db, project_id=1, user_id=3, run_id=snap["run_id"], suite_id="credit", promote_to_pack=True)
    assert impact(db, scope, row.rule_key)["suite_ids"] == ["credit"]
    runner = DeclarativeScenarioRunner(http_client_factory=factory)

    def rerun():
        return service.launch_suite_run(
            db, project_id=1, user_id=3, pack_slug=scope.pack_slug, suite_id="credit", runner=runner
        )

    assert rerun()["outcome"] == "PASS"
    next_row = propose(db, scope, Definition.model_validate(definition(120)), actor="review", parent_id=row.id)
    review(db, scope, next_row.id, action="approve", actor="qa")
    before = len(traffic)
    assert rerun()["outcome"] == "BLOCKED"
    assert len(traffic) == before
    assert not rt.get_run_snapshot(db, project_id=1, run_id=snap["run_id"])["can_crystallize"]


def test_requested_surfaces_do_not_split_a_specific_page_into_two_channels():
    from app.qa_agent.business.planning import _channels, _unmapped
    from app.qa_agent.business.contracts import Source

    config = Definition.model_validate(definition())
    api = config.sources[0]
    h5 = Source(name="mobile", path="/view", channel="h5", selectors={"sku": "#code"})
    admin = Source(name="backoffice", path="/view", channel="admin", selectors={"sku": "#code"})
    mobile = config.model_copy(update={"sources": [api, h5]})
    both = config.model_copy(update={"sources": [api, h5, admin]})
    for term in ("移动网页", "H5 页面", "手机端页面"):
        assert not _channels("核对" + term, mobile, [])
    assert _channels("跨端检查", mobile, [])
    assert _channels("检查移动网页和PC页面", both, [])
    assert _channels("全端检查", both, [])
    for query in ("跨端核对移动网页和管理后台页面", "核验H5与管理端全端一致"):
        assert not _channels(query, both, [])
        assert not _unmapped(query, both, "QY-731", [], False)
    assert _unmapped("核对移动网页和管理端以及积分", both, "QY-731", [], False)


@pytest.mark.parametrize("reverse", [False, True])
def test_redelivery_cannot_substitute_boolean_for_numeric_data(reverse):
    data = sample()
    data["/api/orders/QY-731"]["redeemed"] = 1
    entries = data["/api/ledger/M-52"]["entries"]
    entries[-1]["points"] = 1
    entries.append({**entries[-1], "points": True})
    if reverse:
        entries.reverse()
    result = execute(data)
    assert result["outcome"] == "BLOCKED"
    assert any("冲突" in row.get("reason", "") for row in result["checks"])
    assert evaluate(frozen(), replay_reader(result["snapshots"]))["outcome"] == "BLOCKED"


def test_sum_cannot_round_away_a_small_extra_entry():
    data = sample()
    data["/api/orders/QY-731"]["redeemed"] = 10**14
    entries = data["/api/ledger/M-52"]["entries"]
    entries[-1]["points"] = 10**14
    entries.append({**entries[-1], "id": "adjustment", "points": 1e-15})
    rule = definition()
    rule["checks"][1]["expected"] = 2
    for _ in range(2):
        result = execute(data, rule)
        assert status(result)["points"] == "FAIL"
        assert next(c for c in result["checks"] if c["id"] == "points")["actual"] == "100000000000000.000000000000001"
        assert evaluate(frozen(rule), replay_reader(result["snapshots"]))["outcome"] == "FAIL"
        entries.reverse()


@pytest.mark.parametrize(
    "start,finish,mark,expected",
    [
        ("08:00:00.000000001Z", "08:00:45.000000001Z", "08:00:46Z", "PASS"),
        ("08:00:00.000000001Z", "16:00:45.000000002+08:00", "08:00:46Z", "FAIL"),
        ("08:00:00.000000001Z", "08:00:45Z", "08:00:45Z", "BLOCKED"),
        ("08:00:00.000000001Z", "08:00:00Z", "08:00:46Z", "FAIL"),
        ("08:00:00Z", "08:00:45.0000000001Z", "08:00:46Z", "BLOCKED"),
    ],
)
def test_business_times_never_drop_fractional_deadlines(start, finish, mark, expected):
    data = sample()
    data["/api/orders/QY-731"]["cancelled_at"] = "2026-01-02T" + start
    ledger = data["/api/ledger/M-52"]
    ledger["entries"][-1]["at"] = "2026-01-02T" + finish
    ledger["as_of"] = "2026-01-02T" + mark
    result = execute(data)
    assert status(result)["deadline"] == expected
    assert evaluate(frozen(), replay_reader(result["snapshots"]))["outcome"] == expected


@pytest.mark.parametrize("value", ["2.0000000000000001", '0,"released":2', "NaN", "2.0000", "2e0"])
def test_raw_service_response_must_have_unambiguous_fields_and_roundtrip_values(value):
    data = sample()

    def handle(req):
        if "/stock/" in req.url.path:
            raw = '{"source_order":"QY-731","sku":"LT-8","released":' + value + "}"
            return httpx.Response(200, text=raw, headers={"content-type": "application/json"})
        return httpx.Response(200, json=data[req.url.path])

    expected = "PASS" if value in {"2.0000", "2e0"} else "BLOCKED"
    result = execute(handler=handle)
    assert status(result)["qty"] == expected
    assert evaluate(frozen(), replay_reader(result["snapshots"]))["outcome"] == expected


@pytest.mark.parametrize(
    "hint",
    [
        {"hasMore": True},
        {"next_cursor": 0},
        {"partial": True},
        {"truncated": True},
        {"total": 3},
        {"pagination": {"has_more": True}},
        {"totalCount": 4},
    ],
)
def test_nested_collection_does_not_hide_unread_rows(hint):
    data = sample()
    ledger = data["/api/ledger/M-52"]
    data["/api/ledger/M-52"] = {"page": {**ledger, **hint}}
    rule = definition()
    rule["sources"][-1].update(rows="page.entries", watermark="page.as_of")
    result = execute(data, rule)
    assert result["outcome"] == "BLOCKED"
    assert evaluate(frozen(rule), replay_reader(result["snapshots"]))["outcome"] == "BLOCKED"


@pytest.mark.parametrize("more,total,expected", [(True, 2, "BLOCKED"), (False, 3, "BLOCKED"), (False, 2, "PASS")])
def test_nested_end_cursor_cannot_contradict_enclosing_metadata(more, total, expected):
    data = sample()
    data["/api/ledger/M-52"].update(page={"next": None}, hasMore=more, total=total)
    rule = definition()
    rule["sources"][-1].update(cursor_param="cursor", next_cursor="page.next")
    result = execute(data, rule)
    assert result["outcome"] == expected
    assert evaluate(frozen(rule), replay_reader(result["snapshots"]))["outcome"] == expected


def test_explicit_quantity_does_not_round_the_user_expectation(workspace):
    _, _, run, _, traffic, *_ = workspace
    request = "请只读核验订单 QY-731 商品数量是否为 2.0000000000000001 件"
    result = run(request)
    assert result["report"]["release_verdict"] != "GO"
    assert not traffic


def test_review_and_simulation_distinguish_a_boolean_rule_from_one(workspace):
    from app.qa_agent.business.execution import recompute
    from app.qa_agent.business.registry import propose, review
    from app.qa_agent.business.simulation import simulate
    from app.qa_agent.business.workspace import diff

    db, scope, run, payload, *_ = workspace
    rule = definition()
    rule["checks"].append(
        {"id": "flag", "label": "释放标记", "kind": "eq", "source": "stock", "field": "confirmed", "expected": 1}
    )
    parent = propose(db, scope, Definition.model_validate(rule), actor="qa")
    review(db, scope, parent.id, action="approve", actor="lead")
    payload["/api/stock/LT-8"]["confirmed"] = "1"
    task = run("核对退回 QY-731")
    assert task["report"]["release_verdict"] == "NEEDS_INFO"
    rule["checks"][-1]["expected"] = True
    child = propose(db, scope, Definition.model_validate(rule), parent_id=parent.id, actor="qa")
    assert child.status == "pending" and child.id != parent.id
    changes = diff(parent.definition, child.definition)
    assert [x["field"] for x in changes] == ["checks.flag.expected"]
    assert type(changes[0]["before"]) is int and changes[0]["after"] is True
    trial = simulate(db, scope, child.id)
    assert trial["flipped"] == 0 and trial["unavailable"] == 0
    assert [c["check_id"] for c in trial["items"][0]["changes"]] == ["flag"]
    review(db, scope, child.id, action="approve", actor="lead")
    assert recompute(db, 1, task["run_id"], use_current=True)["changed"] == ["flag"]
    payload["/api/stock/LT-8"]["confirmed"] = True
    assert run("核对退回 QY-731")["report"]["release_verdict"] == "GO"


def test_boolean_filter_change_requires_a_new_observation():
    from app.core.exceptions import APIException
    from app.qa_agent.business.execution import require_same_projection

    rule = definition()
    rule["sources"][-1]["filters"]["eligible"] = 1
    original = frozen(rule)
    rule["sources"][-1]["filters"]["eligible"] = True
    with pytest.raises(APIException):
        require_same_projection(original, Definition.model_validate(rule))
