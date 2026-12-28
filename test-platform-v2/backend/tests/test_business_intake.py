"""Cold-start intake, repeated imports, capacity, and failure atomicity."""

import json

import httpx
import pytest

from app.core.exceptions import APIException
from app.models.environment import Environment
from app.models.qa_agent import QaAgentPack
from app.models.qa_governance import QaReleaseVersion
from app.qa_agent import governance_store, onboarding, service
from app.qa_agent.intake import parse_onboarding_document
from app.qa_agent.react_agent import _search_catalog, load_pack_api_catalog


def spec(items):
    return {
        "openapi": "3.0.0",
        "paths": {
            f"/api/{n}/{{key}}": {
                "get": {
                    "operationId": f"read{n}",
                    "summary": f"藏书归还{n}",
                    "security": [{"bearer": []}],
                    "responses": {
                        "200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/List"}}}}
                    },
                }
            }
            for n in items
        },
        "components": {
            "schemas": {
                "List": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "accessToken": {"type": "string", "example": "not-for-catalog"},
                            "code": {"type": "string", "description": "图书号"},
                        },
                    },
                }
            }
        },
    }


def test_mixed_complete_stable_and_scoped(db_session):
    def factory(_timeout):
        return httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=spec(range(100)))))

    first = parse_onboarding_document(
        content="\n".join(f"规定藏书第{i}册必须登记" for i in range(51)),
        openapi_url="https://example.test/schema?sig=do-not-store",
        client_factory=factory,
    )
    assert first["source_type"] == "mixed" and len(first["documents"]) == 2
    assert len(first["rules"]) == 151 and len(first["requirement_points"]) == 151
    assert "do-not-store" not in str(first) and "not-for-catalog" not in str(first)
    second = parse_onboarding_document(content=json.dumps(spec(reversed(range(100)))))
    assert sorted(r["id"] for r in second["rules"]) == sorted(r["id"] for r in first["rules"][51:])
    cmd = onboarding.IntakeRequest(
        slug="book",
        display_name="新项目",
        urls={"api_url": "https://api.example.test/api"},
        **{key: first[key] for key in ("endpoints", "documents", "rules")},
    )
    result = onboarding.complete(db_session, 1, 1, cmd)
    assert result["counts"] == {"endpoints": 100, "rules": 151, "pages": 0}
    with pytest.raises(APIException, match="已存在"):
        onboarding.complete(db_session, 1, 1, cmd)
    cmd.mode = "supplement"
    cmd.rules, cmd.endpoints = second["rules"], second["endpoints"]
    for _ in range(2):
        assert onboarding.complete(db_session, 1, 1, cmd)["counts"] == result["counts"]
    cmd.rules, cmd.endpoints = [{"title": "新增一条规则"}], []
    assert onboarding.complete(db_session, 1, 1, cmd)["counts"]["rules"] == 152
    assert db_session.query(Environment).count() == db_session.query(QaReleaseVersion).count() == 1
    catalog = load_pack_api_catalog(service.resolve_pack_for_project(db_session, 1, "book"))
    assert len(catalog) == 100
    assert _search_catalog(catalog, "检查藏书归还") and _search_catalog(catalog, "read99")[0]["path"] == "/api/99/{key}"
    assert catalog[0]["auth_required"] and catalog[0]["params"][0]["name"] == "key"
    assert [field["path"] for field in catalog[0]["fields"]] == ["[].code"]
    assert service.resolve_pack_for_project(db_session, 2, "book") is None


def test_overflow_and_bad_contract_fail_visibly():
    with pytest.raises(APIException, match="2001.*2000.*1 条"):
        parse_onboarding_document(content="\n".join(f"第{i}项应满足要求" for i in range(2001)))
    with pytest.raises(APIException, match="语法"):
        parse_onboarding_document(filename="bad.yaml", content="openapi: [broken")


def test_route_shape_51_rules_and_late_failure_retries(client, db_session, auth_headers, monkeypatch):
    params = {
        "slug": "library",
        "display_name": "借阅",
        "urls": {"web_url": "https://example.test"},
        "routes": [{"path": "/catalog"}, {"path": "/catalog"}, {"path": "/reader"}],
        "controls": [{"selector": "#reserve"}],
        "rules": [{"title": f"应核销第{i}本"} for i in range(51)],
    }
    with monkeypatch.context() as ctx:

        def broken(*_):
            raise ValueError("simulated")

        ctx.setattr(onboarding, "_environment", broken)
        with pytest.raises(APIException, match="回滚"):
            onboarding.complete(db_session, 1, 1, onboarding.IntakeRequest(**params))
        assert db_session.query(QaReleaseVersion).count() == db_session.query(QaAgentPack).count() == 0
    res = client.post("/api/v1/qa-agent/onboarding/complete", json=params, headers=auth_headers)
    assert res.status_code == 200, res.text[:300]
    data = res.json()["data"]
    assert data["counts"] == {"pages": 3, "rules": 51, "endpoints": 0}
    assert {p["route"] for p in data["pack"]["ui_map"].values()} == {"/", "/catalog", "/reader"}
    assert all(page["page_id"] == k for k, page in data["pack"]["ui_map"].items())


def test_preflight_matches_private_endpoint_grant(db_session):
    seen = []

    def observe(req):
        seen.append(str(req.url))
        return httpx.Response(200)

    def probe(url, allow):
        result = governance_store.run_onboarding_preflight(
            db_session,
            project_id=1,
            urls={"api_url": url},
            allow_private=allow,
            denied_paths=["/pay", "/withdraw", "/refund"],
            client_factory=lambda _: httpx.Client(transport=httpx.MockTransport(observe)),
        )
        return result["checks"][0]["ok"]

    target = "http://127.0.0.1:5107"
    assert not probe(target, False)
    assert not probe(target + "/pay", True)
    assert not probe("http://169.254.169.254", True)
    assert probe(target, True)
    assert len(seen) == 1
    data = onboarding.IntakeRequest(slug="local", display_name="local", urls={"api_url": target}, allow_private=True)
    pack = onboarding.complete(db_session, 1, 1, data)["pack"]
    assert pack["target_boundary"]["allow_private_cidrs"] == ["127.0.0.1/32"]


def test_observed_requests_are_template_only_scoped_hints_not_approved_rules(db_session):
    from app.qa_agent.business.workspace import workspace
    from app.qa_agent.engine.knowledge_scope import KnowledgeScope

    raw = parse_onboarding_document(content=json.dumps(spec([8])))
    cmd = onboarding.IntakeRequest(
        slug="hints",
        display_name="发现接口",
        urls={"web_url": "https://example.test/web", "api_url": "https://api.example.test/api"},
        endpoints=raw["endpoints"],
        xhr_hints=[
            "https://api.example.test/api/8/actual-id?signature=private",
            "https://api.example.test/api/8/another",
            "https://external.example.test/api/8/other",
            "https://api.example.test/api/profile/me",
        ],
    )
    created = onboarding.complete(db_session, 1, 1, cmd)
    cmd.mode = "supplement"
    assert onboarding.complete(db_session, 1, 1, cmd)["learning"] == created["learning"]
    scope = KnowledgeScope(1, "hints", created["version"]["id"])
    view = workspace(db_session, scope)
    assert not view["revisions"] and len(view["signals"]) == 1
    only = view["signals"][0]
    assert only["endpoint"] == "/api/8/{key}" and only["review_status"] == "pending" and only["count"] == 1
    assert all(term not in str(only) for term in ("actual-id", "private", "profile", "another"))
    assert not workspace(db_session, KnowledgeScope(1, "hints"))["signals"]


def test_imported_field_meaning_survives_generated_titles_through_drafting():
    """FastAPI generates a title even when a PRD uses the field's Chinese description."""
    from app.qa_agent.business.drafting import _build

    def operation(props):
        schema = {"type": "object", "properties": props}
        return {"get": {"responses": {"200": {"content": {"application/json": {"schema": schema}}}}}}

    identifier = {"type": "string", "title": "业务号", "description": "   "}
    doc = {
        "openapi": "3.1.0",
        "paths": {
            "/note/{noteId}": operation(
                {
                    "noteId": identifier,
                    "state": {"type": "string", "title": "State", "description": "单据状态"},
                    "declared": {"type": "integer", "title": "Declared", "description": "计划数量"},
                }
            ),
            "/scan/{noteId}": operation(
                {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "noteId": identifier,
                                "accepted": {"type": "integer", "title": "Accepted", "description": "扫码数量"},
                                "duration": {"type": "integer", "title": "Duration", "description": "接口耗时"},
                            },
                        },
                    },
                }
            ),
        },
    }
    parsed = parse_onboarding_document(content=json.dumps(doc))
    apis = {ep["path"]: ep for ep in parsed["endpoints"]}
    assert apis["/note/{noteId}"]["fields"][0]["description"] == "业务号"
    draft, notes = _build(
        apis,
        "/note/{noteId}",
        "只对单据状态为 READY 的单据，扫码数量合计要等于计划数量",
        "签收",
        ["扫码收货"],
        "单据",
        "",
        [],
    )
    assert draft["applies"] == {"state": "READY"}
    assert [(c["kind"], c["field"], c["reference"]) for c in draft["checks"]] == [("sum", "accepted", "main.declared")]
    assert any("duration" in note for note in notes)


def test_outer_rollback_removes_completed_intake(db_session):
    db_session.commit()
    cmd = onboarding.IntakeRequest(
        slug="rollback", display_name="外部事务", urls={"api_url": "https://api.example.test/api"}
    )
    created = onboarding.complete(db_session, 1, 1, cmd)
    assert created["version"]["id"]
    db_session.rollback()
    assert service.resolve_pack_for_project(db_session, 1, cmd.slug) is None
    assert not db_session.query(QaReleaseVersion).filter_by(pack_slug=cmd.slug).count()


def test_pinned_api_keeps_project_tls_path_and_dns_boundary(monkeypatch, db_session):
    import ipaddress

    from app.qa_agent import target_access as access

    base = "https://preview.example.test:8443/api"
    ip = "10.1.2.3"
    monkeypatch.setenv("QA_AGENT_TEST_API_PINS", json.dumps({"1": {base: ip}}))
    monkeypatch.setattr(access, "resolve_addresses", lambda *_: {ipaddress.ip_address(ip)})
    pin = access.api_pin_digest(1, base)
    assert pin and not access.api_pin_digest(2, base) and not access.api_pin_digest(1, base + "/other")
    guard = access.onboarding_guard([base], True, ["/api/forbidden"])
    target, opts = access.api_connection(base + "/health", guard, 1, base, pin)
    assert target == f"https://{ip}:8443/api/health"
    assert opts["headers"]["Host"] == "preview.example.test:8443"
    assert opts["extensions"]["sni_hostname"] == "preview.example.test"
    for suffix in ("/forbidden", "/../other"):
        with pytest.raises(APIException):
            access.api_connection(base + suffix, guard, 1, base, pin)
    for path in ("//wrong", "/../outside", "/q?a=1", "/x#y", "https://wrong"):
        with pytest.raises(APIException):
            access.probe_url(base, path)
    seen = []
    result = governance_store.run_onboarding_preflight(
        db_session,
        project_id=1,
        urls={"api_url": base},
        api_probe_path="/health",
        allow_private=True,
        client_factory=lambda _: httpx.Client(
            transport=httpx.MockTransport(lambda req: seen.append(req) or httpx.Response(200))
        ),
    )
    assert result["checks"][0]["ok"] and str(seen[0].url) == target
    monkeypatch.setattr(access, "resolve_addresses", lambda *_: {ipaddress.ip_address("10.1.2.4")})
    with pytest.raises(APIException):
        access.api_connection(base, guard, 1, base, pin)
    monkeypatch.setenv("QA_AGENT_TEST_API_PINS", json.dumps({"1": {base: "127.0.0.1"}}))
    with pytest.raises(APIException):
        access.api_pin_digest(1, base)
    monkeypatch.delenv("QA_AGENT_TEST_API_PINS")
    with pytest.raises(APIException):
        access.api_connection(base, guard, 1, base, pin)


def test_grouped_collection_keeps_identity_and_date_separate():
    from app.qa_agent.business.contracts import Source
    from app.qa_agent.business.drafting import _build
    from app.qa_agent.business.evaluate import Missing, read
    from app.qa_agent.business.observations import _payload

    ops = {
        "/inventory": {
            "fields": [
                {"path": "traceId", "type": "string"},
                {"path": "requestId", "type": "string"},
                {"path": "data.groups[].items", "type": "array"},
                {"path": "data.groups[].items[].id", "type": "string"},
                {"path": "data.groups[].items[].owner_id", "type": "string"},
                {"path": "data.other[].id", "type": "string"},
            ],
            "params": [{"in": "query", "required": True, "name": "day"}],
        }
    }

    def suggest(text):
        return _build(ops, "/inventory", text, "盘点", ["盘点"], "商品", "", [])

    pending, _ = suggest("盘点")
    assert not pending["identity"]
    draft, notes = suggest("盘点 data.groups[].items")
    src = draft["sources"][0]
    assert draft["identity"] == "id" and not src["bindings"] and any("day" in note for note in notes)
    assert "fixed_query" not in Source(**src).model_dump()
    source = Source(**src, fixed_query={"day": "20260101"})
    assert source.model_dump()["fixed_query"] == {"day": "20260101"}
    for extra in ({"bindings": {"day": "$subject"}}, {"cursor_param": "day"}, {"collection": False}):
        with pytest.raises(ValueError):
            Source(**{**src, **extra}, fixed_query={"day": "20260101"})
    for fixed in ({"token": "x"}, {"day": "a&b"}, {"unknown": "https://invalid"}):
        with pytest.raises(ValueError):
            Source(**src, fixed_query=fixed)
    first = {"items": [{"id": "A"}]}
    second = {"items": [{"id": "B", "stock": [[1, 2]]}]}

    def load(group):
        return _payload({"data": {"groups": [first, group]}}, source)

    rows = load(second)
    assert len(rows) == 2 and read(rows, "1.stock.0.1") == 2 and read({"0": "a"}, "0") == "a"
    for path in ("-1", "01", "2", "1.stock.0.2"):
        with pytest.raises(Missing):
            read(rows, path)
    for bad in ({}, None, {"items": {}}, {**second, "has_more": True}, {**second, "meta": {"total": 2}}):
        with pytest.raises(Missing):
            load(bad)


def test_direct_pack_pin_requires_management_permission(monkeypatch):
    from app.api.v1 import qa_agent

    def denied(*args):
        raise PermissionError

    monkeypatch.setattr(qa_agent, "_manage", denied)
    body = qa_agent.PackUpsertIn(
        slug="pin", display_name="Test", environments={"test": {"name": "test", "api_pin_digest": "a" * 64}}
    )
    with pytest.raises(PermissionError):
        qa_agent.upsert_pack(body, current=None, db=None)


def test_grouped_subject_reads_reviewed_query_and_rejects_duplicate_and_missing_ids():
    from tests.test_business_checks import definition, execute, sample

    rule = definition(120)
    root = rule["sources"][0]
    root.update(
        path="/api/warehouse",
        rows="groups[].orders",
        bindings={},
        fixed_query={"day": "20260101"},
        collection=True,
        complete=True,
    )
    payload = sample()
    order = payload["/api/orders/QY-731"]
    other = {**order, "order_no": "QY-730"}
    group = {"orders": [order]}
    payload["/api/warehouse"] = {"groups": [{"orders": [other]}, group]}
    received = []

    def respond(req):
        received.append(req.url)
        return httpx.Response(200, json=payload[req.url.path])

    assert execute(rule=rule, handler=respond)["outcome"] == "PASS"
    assert str(received[0].params) == "day=20260101"
    assert all(not url.query for url in received[1:])
    for rows in ([order, order], [], [other]):
        received.clear()
        group["orders"] = rows
        result = execute(rule=rule, handler=respond)
        assert result["outcome"] == "BLOCKED" and len(received) == 1
        if not rows:
            assert "当前集合未匹配" in result["checks"][0]["reason"]
