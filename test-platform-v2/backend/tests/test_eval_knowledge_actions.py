"""Project-scoped review, manual observations and browser XMind uploads."""
import io
import json
import zipfile

from app.models.eval_set import EvalItem, EvalSet, KnowledgePatch
from app.models.knowledge import KnowledgeSource
from tests.eval_proof import proof


def _archive(content, name="content.json"):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, content)
    return stream.getvalue()


def test_upload_filters_deduplicates_and_indexes(client, auth_headers, db_session, monkeypatch):
    embedded = []
    monkeypatch.setattr("app.api.v1.knowledge_business.embed_pending_chunks_in_new_session",
                        lambda project_id, source_id: embedded.append((project_id, source_id)))
    url = "/api/v1/knowledge/import-xmind"
    data = _archive(json.dumps([{"rootTopic": {"title": "足球赛事回放"}}]))

    def upload(name, content):
        return client.post(url, headers=auth_headers, files={"file": (name, content)})

    assert upload("cases.zip", data).status_code == 422
    assert upload("cases.xmind", b"broken").status_code == 422
    assert upload("中心主题.xmind", data).status_code == 422
    assert upload("cases.xmind", _archive(" " * (8 * 1024 * 1024 + 1))).status_code == 422
    assert upload("cases.xmind", b"x" * (10 * 1024 * 1024 + 1)).status_code == 413
    result = upload("../cases.xmind", data).json()["data"]
    assert result["path_count"] == 1 and result["total_chunks"] > 0
    assert db_session.get(KnowledgeSource, result["source_id"]).source_ref == "upload:cases.xmind"
    assert upload("cases.xmind", data).json()["data"]["deduplicated"]
    assert embedded == [(1, result["source_id"])]
    legacy = _archive("<map><sheet><topic><title>篮球比赛</title></topic></sheet></map>", "content.xml")
    assert upload("old.XMIND", legacy).json()["data"]["path_count"] == 1


def test_review_queue_is_project_scoped_and_embeds_only_applied_source(client, auth_headers, db_session, monkeypatch):
    embedded = []
    monkeypatch.setattr("app.services.knowledge.vectorize.embed_pending_chunks_in_new_session",
                        lambda project_id, source_id: embedded.append((project_id, source_id)))
    url = "/api/v1/knowledge/patches"
    patches = [KnowledgePatch(project_id=project, proposed_title="赛事回放", proposed_content="完场后可查看比赛回放")
               for project in [1, 1, 2]]
    db_session.add_all(patches)
    db_session.commit()
    ids = [p.id for p in patches]
    rows = client.get(url, headers=auth_headers, params={"status": "pending"}).json()["data"]
    assert [row["id"] for row in rows] == ids[1::-1]
    older = client.get(url, headers=auth_headers, params={"before_id": ids[1]}).json()["data"]
    assert [row["id"] for row in older] == [ids[0]]

    def decide(idx, decision):
        return client.post(f"{url}/{ids[idx]}/apply", headers=auth_headers, json={"decision": decision})

    assert decide(2, "apply").status_code == 404
    assert decide(1, "reject").json()["data"]["patch"]["status"] == "rejected"
    applied = decide(0, "apply").json()["data"]
    assert applied["patch"]["status"] == "applied"
    assert decide(0, "reject").status_code == 422
    assert embedded == [(1, applied["kb_result"]["source_id"])]


def test_manual_outcome_recomputes_without_completing_unfinished_items(client, auth_headers, db_session):
    es = EvalSet(project_id=1, title="手测", status="in_review", quality_score=95, pack_slug="demo-webapp")
    db_session.add(es)
    db_session.flush()
    items = [EvalItem(eval_set_id=es.id, item_code=code, dimension="contract", title="比分",
                      execution_mode="manual_only", priority="P0", is_hard_gate=True) for code in ("A", "B")]
    db_session.add_all(items)
    db_session.flush()
    from app.services.eval import eval_service
    eval_service.approve_and_dispatch_eval_set(db_session,1,es.id,user_id=1)
    db_session.commit()

    def record(item, outcome):
        return client.post(f"/api/v1/eval-sets/{es.id}/items/{item.id}/outcome", headers=auth_headers,
                           json={"outcome": outcome, "summary": {"note": "核对完场比分", **proof(item.id)}}).json()["data"]

    assert record(items[0], "PASS")["release_verdict"] == "PENDING"
    first = record(items[0], "FAIL")
    assert first["status"] == "running" and first["release_verdict"] == "NO_GO"
    assert first["items"][0]["execution_summary"]["note"] == "核对完场比分"
    assert record(items[1], "PASS")["status"] == "completed"
    assert client.post(f"/api/v1/eval-sets/{es.id}/items/{items[0].id}/outcome", headers=auth_headers,
                       json={"outcome":"PASS","summary":{"note":"复测完场比分",**proof("again")}}).status_code == 422
