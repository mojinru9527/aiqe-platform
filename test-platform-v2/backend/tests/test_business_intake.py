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
