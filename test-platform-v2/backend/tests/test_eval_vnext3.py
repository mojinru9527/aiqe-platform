"""Fixed expected outcomes, with a real temporary Git history and project database."""

import json
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

from app.models.defect import Defect
from app.models.eval_set import EvalItem
from app.services.eval import collectors, eval_generator, eval_service, news_evidence, planning, strategy
from app.services.eval.change_sources import contracts, git_changes
from tests.test_eval_vnext2 import REQ, SHA, browser, fixture_data

CASES = json.loads((Path(__file__).parent / "fixtures/eval_vnext3.json").read_text("utf8"))
CHANNELS = planning.CHANNELS
PATH = "/ee/news/list_visible"
OP = {"responses": {"200": {"description": "accepted"}}}


def snapshots(case):
    before = {"openapi": "3.0.1", "paths": {PATH: {"post": deepcopy(OP)}}}
    if case == "ref":
        before["components"] = {
            "schemas": {
                "News": {"properties": {"nested": {"$ref": "#/components/schemas/News"}, "name": {"type": "string"}}}
            }
        }
        before["paths"][PATH]["post"]["responses"]["200"]["content"] = {
            "application/json": {"schema": {"$ref": "#/components/schemas/News"}}
        }
    after = deepcopy(before)
    op = after["paths"][PATH]["post"]
    if case.startswith("add-"):
        after["paths"]["/" + case[4:] + "/feed"] = {"get": OP}
    elif case.startswith("drop-"):
        before["paths"]["/" + case[5:] + "/feed"] = {"get": OP}
    elif case == "verb":
        after["paths"][PATH] = {"get": OP}
    elif case == "query":
        op["parameters"] = [{"name": "locale", "in": "query", "required": True}]
    elif case == "response":
        op["responses"]["400"] = {"description": "invalid"}
    elif case == "body":
        op["requestBody"] = {"required": True}
    elif case == "ref":
        after["components"]["schemas"]["News"]["properties"]["name"]["type"] = "integer"
    elif case == "inherited":
        after["paths"][PATH]["parameters"] = [{"name": "node", "in": "header"}]
    elif case == "security":
        after["security"] = [{"token": []}]
    elif case == "unrelated-schema":
        after["components"] = {"schemas": {"Unrelated": {"type": "string"}}}
    return dict(openapi_before=before, openapi_after=after)


def commits(root, path):
    def run(*args):
        return (
            subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "user.name=fixture",
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ]
            )
            .decode()
            .strip()
        )

    run("init", "-q")
    run("commit", "-qm", "base", "--allow-empty")
    base = run("rev-parse", "HEAD")
    f = root / path
    f.parent.mkdir(exist_ok=True, parents=True)
    f.write_text("private contents")
    run("add", "-f", "--", path)
    run("commit", "-qm", "change")
    return dict(git_base=base, git_head=run("rev-parse", "HEAD"))


def title_record(case):
    req = REQ if case == "prohibited" else REQ.replace("不得存在占位标题", "标题与接口一致")
    spec = planning.news_plan("demo-webapp", req, CHANNELS)[1][-1]["executable_spec"]
    data = fixture_data("")
    if case in ("configured", "prohibited", "conflict"):
        for p in ("initial", "returned"):
            data[p]["rows"][0]["title"] = "this is title"
    visit = browser(data, "", CHANNELS[1], spec["url"])
    if case == "conflict":
        data["returned"]["rows"][0]["title"] = "edited"
    if case == "local":
        visit["news_views"][0]["titles"][0] = "this is title"
    if case == "missing":
        visit["news_views"][0]["titles"] = []
    snap = {"api": data, CHANNELS[1]: (visit, {p: SHA for p in data})}
    return news_evidence.record(snap, CHANNELS[1], spec)


@pytest.mark.parametrize("row", CASES, ids=[r["case"] for r in CASES])
def test_fixed_strategy(db_session, monkeypatch, tmp_path, row):
    source, case = row["source"], row["case"]
    if source == "title":
        result = title_record(case)
        assert result["outcome"] == row["expected"]
        first = result["device"]["news"][0]
        assert bool(first.get("shared_placeholders")) == (case in ("configured", "prohibited"))
        assert bool(first.get("title_mismatches")) == (case == "local")
        return
    kwargs = {}
    if source == "git":
        monkeypatch.setenv("QA_AGENT_GIT_ROOT_1", str(tmp_path))
        kwargs = commits(tmp_path, case)
    elif source == "defect":
        status, severity = case.split("-")
        db_session.add(
            Defect(
                project_id=2 if status == "foreign" else 1,
                is_draft=status == "draft",
                title="首页" if status in ("unrelated", "description") else "新闻列表异常",
                description="资讯" if status == "description" else "",
                severity=severity,
                status=status if status not in ("description", "draft", "foreign", "unrelated") else "open",
            )
        )
    else:
        kwargs = snapshots(case)
    result = strategy.collect(db_session, 1, REQ, [], CHANNELS, **kwargs)
    assert "private contents" not in json.dumps(result)
    risks = result["risks"]
    assert (risks[0]["priority"] if risks else None) == row["priority"]
    if row.get("client"):
        assert row["client"] in risks[0]["clients"]
    if source == "git" and not risks:
        assert result["skipped"][0]["ref"] == case
    items = []
    strategy.apply(result, items, REQ)
    assert len(items) == len(risks)
    for item, risk in zip(items, risks, strict=True):
        assert item["is_hard_gate"] == (risk["priority"] == "P0")
        assert item["execution_mode"] == "manual_only"
        assert item["item_code"] == risk["item_code"]


def test_corpus():
    assert len({r["case"] for r in CASES}) == len(CASES) == 50
    assert {r["source"] for r in CASES} == {"git", "api", "title", "defect"}


def test_invalid_sources(tmp_path, monkeypatch):
    monkeypatch.setenv("QA_AGENT_GIT_ROOT_1", str(tmp_path))
    monkeypatch.delenv("QA_AGENT_GIT_ROOT_2", raising=False)
    base, head = commits(tmp_path, "src/News.java").values()
    for args in [(1, head, base), (1, base, None), (1, base, "--stat"), (1, "f" * 40, head), (2, base, head)]:
        with pytest.raises(ValueError):
            git_changes(*args)
    assert git_changes(1, head, head)["files"] == []
    assert git_changes(1, None, None) == {"state": "missing"}
    doc = snapshots("ref")["openapi_before"]
    for other in (None, {}, {"openapi": "3", "paths": []}, {"openapi": "3.0", "paths": {"/test": {"get": {}}}}):
        with pytest.raises(ValueError):
            contracts(doc, other)
    for ref in ("https://example.invalid/spec", "file:///config", "#/components/schemas/absent"):
        bad = deepcopy(doc)
        bad["components"]["schemas"]["News"] = {"$ref": ref}
        with pytest.raises(ValueError):
            contracts(doc, bad)


def test_integrated_strategy(db_session, monkeypatch, tmp_path):
    monkeypatch.setenv("QA_AGENT_GIT_ROOT_1", str(tmp_path))
    monkeypatch.setenv("QA_AGENT_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setattr(eval_generator, "_detect_kb_context_and_impact", lambda *_: ([], ["NewsService"]))
    db_session.add(Defect(project_id=1, severity="P1", title="新闻首屏历史问题"))
    es = eval_generator.generate_eval_set(
        db_session,
        1,
        requirement_text="验证英文资讯默认展示足球资讯",
        use_ai=False,
        **commits(tmp_path, "src/News.vue"),
        **snapshots("ref"),
    )
    detail = eval_service.serialize_eval_set_detail(db_session, es)
    refs = detail["source_refs"]
    assert refs["required_stages"] == ["initial", "switched", "returned", "titles"]
    plan = refs["strategy"]
    assert {r["source"] for r in plan["risks"]} == {"git", "api", "defect", "dependency"}
    assert plan["risks"][0]["supports"] == ["EV-001", "EV-002", "EV-003", "EV-004"]
    auto = fixture_data("")
    monkeypatch.setattr(collectors, "api_snapshot", lambda *_: auto)
    monkeypatch.setattr(collectors, "browser_snapshot", lambda client, url, _: browser(auto, "", client, url))
    result = eval_service.approve_and_dispatch_eval_set(db_session, 1, es.id, user_id=1)
    assert len(result["dispatched_runs"]) == 16
    assert result["release_verdict"] == "PENDING"
    assert result["release_breakdown"]["coverage"]["verified"] == 16
    assert result["release_breakdown"]["coverage"]["required"] > 16


def test_no_downgrade_or_deletion(db_session, monkeypatch):
    monkeypatch.setattr(eval_generator, "_detect_kb_context_and_impact", lambda *_: ([], []))
    es = eval_generator.generate_eval_set(
        db_session, 1, requirement_text="验证资讯列表加载", use_ai=False, **snapshots("response")
    )
    result = eval_service.serialize_eval_set_detail(db_session, es)
    first, last = result["items"][0], result["items"][-1]
    assert first["priority"] == last["priority"] == "P0"
    for item in [first, last]:
        for edit in [dict(priority="P2"), dict(review_action="deleted"), dict(is_hard_gate=False)]:
            with pytest.raises(ValueError):
                eval_service.update_eval_item(db_session, 1, es.id, item["id"], **edit)
    db_session.get(EvalItem, last["id"]).review_action = "deleted"
    db_session.flush()
    with pytest.raises(ValueError, match="变更回归范围"):
        eval_service.approve_and_dispatch_eval_set(db_session, 1, es.id, user_id=1)


def test_content_signal_without_path_hints_and_no_source_leak(tmp_path, monkeypatch, db_session):
    monkeypatch.setenv("QA_AGENT_GIT_ROOT_1", str(tmp_path))
    original = commits(tmp_path, "service/util.py")
    (tmp_path / "service/util.py").write_text("require_permission('hidden-value')\nread('/news/list_visible')\n")
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-am",
            "policy",
        ],
        check=True,
    )
    head = subprocess.check_output(["git", "-C", str(tmp_path), "rev-parse", "HEAD"]).decode().strip()
    plan = strategy.collect(
        db_session, 1, "验证英文资讯默认展示足球资讯", [], CHANNELS, git_base=original["git_head"], git_head=head
    )
    assert set(plan["git"]["files"][0]["signals"]) == {"auth", "news"}
    assert strategy.extend_news(plan) and plan["risks"][0]["priority"] == "P0"
    assert "hidden-value" not in json.dumps(plan)


def test_content_review_independent_from_session_failure(db_session, monkeypatch, tmp_path):
    auto = fixture_data("")
    for part in ("initial", "returned"):
        auto[part]["rows"][0]["title"] = "this is title"
    monkeypatch.setattr(eval_generator, "_detect_kb_context_and_impact", lambda *_: ([], []))
    monkeypatch.setenv("QA_AGENT_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setattr(collectors, "api_snapshot", lambda *_: auto)
    monkeypatch.setattr(
        collectors, "browser_snapshot", lambda client, url, _: browser(auto, "failed-resource", client, url)
    )
    es = eval_generator.generate_eval_set(db_session, 1, requirement_text=REQ, use_ai=False)
    eval_service.approve_and_dispatch_eval_set(db_session, 1, es.id, user_id=1)
    synced = eval_service.sync_eval_set_runs(db_session, 1, es.id)
    assert synced["release_verdict"] == "NO_GO"
    assert len(synced["knowledge_patches"]) == 1  # session-only issues are not business regressions
    patches = [p for p in synced["knowledge_patches"] if "内容质量复核" in p["proposed_title"]]
    assert len(patches) == 1 and patches[0]["card_type"] == "business_rule"
