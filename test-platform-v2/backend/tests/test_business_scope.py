"""Knowledge causality, retrieval isolation, source retirement and frozen context."""

import json

import httpx
import pytest

from app.core.exceptions import APIException
from app.models.knowledge import KnowledgeChunk, KnowledgeEntity, KnowledgeRelation, KnowledgeSource
from app.models.qa_governance import QaKnowledgeFeedbackLog as Feedback
from app.qa_agent import governance_store, service
from app.qa_agent.engine.knowledge_hub import effective_catalog, retrieve_test_knowledge, revoke_reference
from app.qa_agent.engine.runtime import AgentRuntime
from app.qa_agent.react_agent import search_knowledge_and_requirements


def test_relation_hits_keep_the_contract_without_counting_it_twice():
    from app.qa_agent.engine.knowledge_hub import _merge_endpoints

    route = {"method": "GET", "path": "/stock"}
    link = {**route, "relation_id": 3}
    catalog = {**route, "service": "east", "params": ["sku"]}
    hits = _merge_endpoints([link, link, {**link, "relation_id": 4}], [catalog])
    assert hits == [{**catalog, "relation_id": 3, "relation_ids": [3, 4]}]
    assert "relation_id" not in catalog
    other = {**catalog, "service": "west"}
    assert _merge_endpoints([link], [catalog, other]) == [catalog, other]


def seed(db):
    service.upsert_pack(
        db,
        1,
        1,
        slug="catalog",
        display_name="索引",
        environments={"test": {"name": "test", "api_url": "https://catalog.example.test"}},
        sources={"business_rules": [{"id": "A", "title": "借阅的唯一凭据"}]},
    )
    pack = service.resolve_pack_for_project(db, 1, "catalog")
    ver = governance_store.create_release_version(db, project_id=1, pack_slug=pack.slug, title="1", version_code="1")
    return pack, ver["id"]


def test_both_retrievers_follow_approved_paths_and_ignore_archives(db_session):
    db = db_session
    pack, version = seed(db)
    db.add_all(
        [
            KnowledgeSource(id=1, project_id=1, module_name=pack.slug, status="indexed", title="borrow"),
            KnowledgeSource(id=2, project_id=1, module_name="elsewhere", status="indexed", title="decoy"),
            KnowledgeChunk(id=1, source_id=1, project_id=1, title="读者服务", content="排队预约图书"),
            KnowledgeChunk(id=2, source_id=2, project_id=1, title="排队预约", content="排队预约不应出现"),
            KnowledgeEntity(
                id=1, project_id=1, entity_type="page", name="排队预约", source_id=1, review_status="approved"
            ),
            KnowledgeEntity(
                id=2,
                project_id=1,
                entity_type="api",
                name="GET /available/{slot}",
                source_id=1,
                review_status="approved",
            ),
            KnowledgeRelation(
                id=1,
                project_id=1,
                from_entity_id=1,
                to_entity_id=2,
                relation_type="calls_api",
                metadata_json=json.dumps({"version_id": version}),
            ),
        ]
    )

    def both(vid=version):
        db.flush()
        hub = retrieve_test_knowledge(db, project_id=1, pack=pack, query="排队预约", version_id=vid)
        tool = search_knowledge_and_requirements(db, 1, pack, "排队预约", version_id=vid)
        assert "不应出现" not in str(hub) + str(tool)
        assert hub["relations"] == tool["relations"]
        assert hub["matched_endpoints"] == tool["matched_endpoints"]
        return hub

    assert both()["stats"]["rag_chunks"] == 1 and not both()["relations"]
    db.get(KnowledgeRelation, 1).review_status = "approved"
    assert both()["matched_endpoints"][0]["path"] == "/available/{slot}"
    assert not both(None)["relations"]
    db.get(KnowledgeEntity, 2).name = "GET /v2/{number}"
    assert both()["matched_endpoints"][0]["path"] == "/v2/{number}"
    db.get(KnowledgeEntity, 1).review_status = "rejected"
    assert not both()["relations"]
    db.get(KnowledgeEntity, 1).review_status = "approved"
    db.get(KnowledgeSource, 1).is_deleted = True
    assert not both()["relations"] and not both()["stats"]["rag_chunks"]


def test_rank_before_cap_scope_and_revocation_shadow_old_baseline(db_session):
    db = db_session
    pack, version = seed(db)

    def record(title, *, project=1, slug=pack.slug, vid=None, **extra):
        db.add(
            Feedback(
                project_id=project,
                version_id=vid,
                item_type="rule",
                session_id="review",
                title=title,
                payload_json={"source": "manual_rule", "pack_slug": slug, **extra},
            )
        )

    record("KZR29819 核验")
    record("借阅的唯一凭据", detail="新定义", vid=version)
    for idx in range(1001):
        record(f"书架{idx}", slug=pack.slug if idx % 2 else "sibling")
    for kwargs in (
        {"project": 2},
        {"slug": "sibling"},
        {"vid": "wrong"},
        {"environment": "prod"},
        {"review_status": "pending"},
        {"expires_at": "2000-01-01"},
        {"review_status": "rejected"},
    ):
        record("KZR29819 不应出现", **kwargs)
    db.flush()
    hits = retrieve_test_knowledge(db, project_id=1, pack=pack, query="KZR29819", version_id=version)
    assert [item["title"] for item in hits["items"]] == ["KZR29819 核验"]
    assert search_knowledge_and_requirements(db, 1, pack, "KZR29819", version_id=version)["candidates"]
    active = [r for r in effective_catalog(db, 1, pack.slug, version, "test") if "借阅" in r["title"]]
    assert len(active) == 1 and active[0]["detail"] == "新定义"
    revoke_reference(
        db,
        project_id=1,
        pack_slug=pack.slug,
        rule_id=active[0]["id"],
        version_id=version,
        environment="test",
        actor="reviewer",
    )
    assert not retrieve_test_knowledge(db, project_id=1, pack=pack, query="借阅", version_id=version)["items"]
    assert not search_knowledge_and_requirements(db, 1, pack, "借阅", version_id=version)["candidates"]
    assert retrieve_test_knowledge(db, project_id=1, pack=pack, query="借阅")["items"]
    with pytest.raises(APIException, match="VERSION_SCOPE_MISMATCH"):
        retrieve_test_knowledge(db, project_id=1, pack=pack, query="借阅", version_id="not-a-version")


def test_sync_runtime_freezes_redacted_input_and_denies_unscoped_continuations(db_session):
    db = db_session
    pack, version = seed(db)
    rt = AgentRuntime()
    kwargs = dict(
        project_id=1,
        user_id=8,
        pack_slug=pack.slug,
        version_id=version,
        sync_mode=True,
        instruction="只检查服务探活",
        http_client_factory=lambda _: httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200))),
    )
    result = rt.start_run(
        db, **kwargs, attachments=[{"filename": "input.txt", "excerpt": "token=fake-only\n借阅的唯一凭据"}]
    )
    sid = result["run_id"]
    snap = rt.get_run_snapshot(db, project_id=1, run_id=sid)
    session = snap["session"]
    assert session["attachments"][0]["sha256"] and "fake-only" not in str(session)
    assert session["planning_provenance"]["scope"]["version_id"] == version
    assert any(hit["id"] == "A" for hit in session["planning_provenance"]["knowledge_snapshot"])
    assert snap["report"]["release_verdict"] != "GO"
    for change in (dict(user_id=12), dict(version_id=None), dict(environment="other")):
        with pytest.raises(APIException, match="上次任务"):
            rt.start_run(db, **{**kwargs, **change}, parent_run_id=sid)
    with pytest.raises(APIException, match="12,000"):
        rt.start_run(db, **kwargs, attachments=[{"filename": "input.txt", "excerpt": "z" * 12001}])


def test_business_access_matches_member_role_and_owner_across_projects(client, db_session, admin_user):
    from app.core.deps import CurrentUser, get_current_user
    from app.models.project import Project, ProjectMember

    db = db_session
    db.add(Project(id=2, code="other", name="Other project", owner_id=0, status=1))
    db.add(ProjectMember(project_id=1, user_id=admin_user.id))
    db.commit()
    actor = CurrentUser(user=admin_user, project_id=1, permissions=["mission:list"], system_permissions=[])
    client.app.dependency_overrides[get_current_user] = lambda: actor
    base = "/api/v1/qa-agent/business/"

    def check(*, execute=False, review=False, onboard=False, private=False):
        response = client.get(base + "access")
        assert response.status_code == 200
        assert response.json()["data"] == {
            "user_id": admin_user.id,
            "project_id": actor.project_id,
            "execute": execute,
            "review": review,
            "onboard": onboard,
            "private_targets": private,
        }

    check(execute=True, review=True, onboard=True, private=True)
    actor.project_id = 2
    assert client.get(base + "access").status_code == 403
    db.add(ProjectMember(project_id=2, user_id=admin_user.id))
    db.commit()
    check()
    scope = {"pack_slug": "order"}
    assert client.post(base + "preview", json={**scope, "instruction": "核对工单"}).status_code == 403
    actor.permissions.append("mission:execute")
    check(execute=True)
    action = client.post(base + "revisions/pending/review", json={**scope, "action": "approve"})
    assert action.status_code == 403
    assert client.post(base + "signals/pending/dismiss", json=scope).status_code == 403
    actor.permissions.append("project:manage")
    check(execute=True, onboard=True)
    actor.permissions = ["mission:list", "knowledge:manage"]
    check(review=True)
    actor.permissions = ["*"]
    check(execute=True, review=True, onboard=True, private=True)


@pytest.mark.parametrize("endpoint", ["orchestrate", "v2/runs"])
@pytest.mark.parametrize("case", ["valid", "version", "unknown", "environment", "pack", "unversioned"])
def test_feedback_follows_the_original_session(client, db_session, auth_headers, admin_user, endpoint, case):
    from app.models.qa_governance import QaReleaseVersion
    from app.qa_agent.engine.flywheel import load_effective_knowledge_rules

    db = db_session
    pack, version = seed(db)
    other = governance_store.create_release_version(db, project_id=1, pack_slug=pack.slug, title="2", version_code="2")
    sid = "run-feedback-scope"
    if case != "unknown":
        governance_store.upsert_orchestration_session(
            db,
            project_id=1,
            session_dict={
                "session_id": sid,
                "pack_slug": pack.slug,
                "environment": "test",
                "instruction": "核对借阅",
                "state": "REPORT",
            },
            version_id=None if case == "unversioned" else version,
            mode="unified_run" if endpoint == "v2/runs" else "orchestrate",
        )
    db.commit()
    item = {"title": "会话中的借阅经验", "payload": {"detail": "仅适用于本版本"}}
    if case == "valid":
        # Client-provided labels cannot upgrade a session clue to a manually authored rule.
        item["payload"].update({"source": "manual_rule", "review_status": "approved", "redline": True})
    body = {"items": [item]}
    if case in ("version", "unversioned"):
        body["version_id"] = other["id"]
    elif case == "environment":
        body["items"].append({"title": "其他环境", "payload": {"environment": "prod"}})
    elif case == "pack":
        body["items"].append({"title": "其他范围", "payload": {"pack_slug": "elsewhere"}})
    response = client.post(f"/api/v1/qa-agent/{endpoint}/{sid}/feedback", json=body, headers=auth_headers)
    assert db.get(QaReleaseVersion, other["id"]).fed_back_count == 0
    if case != "valid":
        assert response.status_code == (404 if case == "unknown" else 409)
        assert not db.query(Feedback).filter_by(session_id=sid).count()
        assert db.get(QaReleaseVersion, version).fed_back_count == 0
        return
    assert response.status_code == (201 if endpoint == "v2/runs" else 200)
    row = db.query(Feedback).filter_by(session_id=sid).one()
    assert row.applied_by == admin_user.username and row.version_id == version
    assert row.payload_json["environment"] == "test" and row.payload_json["pack_slug"] == pack.slug
    assert db.get(QaReleaseVersion, version).fed_back_count == 1

    def rules(vid, env):
        return [
            r
            for r in load_effective_knowledge_rules(db, project_id=1, pack_slug=pack.slug, version_id=vid, environment=env)
            if r["title"] == item["title"]
        ]

    assert not rules(other["id"], "test") and not rules(version, "prod")
    if endpoint == "orchestrate":
        assert row.payload_json["source"] == "session_feedback"
        assert "redline" not in row.payload_json and "review_status" not in row.payload_json
        assert rules(version, "test")[0]["authority"] == "lead"
    else:
        assert row.payload_json["review_status"] == "pending" and not rules(version, "test")
