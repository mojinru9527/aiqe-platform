"""A transport observation cannot answer a business question."""

import asyncio
import json

import httpx
import pytest

from app.core.exceptions import APIException
from app.qa_agent import react_agent
from app.qa_agent.business.execution import _record_projection
from app.qa_agent.engine.executors import build_react_runner
from app.qa_agent.engine.flywheel import derive_run_feedback_candidates
from app.qa_agent.engine.runtime import AgentRuntime
from app.qa_agent.orchestrator import SubGoalSpec
from app.qa_agent.pack_loader import discover_packs, stable_digest
from app.qa_agent.primitives.evidence_auditors import audit_notification_channel
from app.qa_agent.runner import ArtifactRecorder
from app.services import ai_client


def test_collector_digests_are_not_customer_numbers_and_observed_values_must_be_redacted(tmp_path):
    from pathlib import Path

    marker = "1" + "8" * 10
    key = marker.ljust(24, "a")
    checksum = marker.rjust(64, "b")
    shot = "art-" + marker.ljust(32, "c")
    payload = {key: {"id": key, "pages": [{"sha256": checksum}], "screenshot": shot, "rows": [{"units": 2}]}}
    recorder = ArtifactRecorder("snap", artifacts_root=tmp_path)
    file = _record_projection(recorder, payload, stable_digest(payload))
    assert file and json.loads(Path(file["path"]).read_text("utf8")) == payload
    for name, observed in (("id", key), ("sha256", checksum), ("screenshot", shot), ("recipient", marker)):
        payload[key]["rows"] = [{name: observed}]
        assert _record_projection(recorder, payload, stable_digest(payload)) is None
    payload[key]["rows"] = []
    recorder.secrets.append(checksum)
    assert _record_projection(recorder, payload, stable_digest(payload)) is None
    assert len(recorder.records) == 1


@pytest.mark.parametrize("invalid", [None, True, "1", 0.5, -1, [], {}])
def test_invalid_counts_cannot_certify_notification_evidence(invalid):
    data = {"shown": 1, "matched": 1, "trusted_click": 1}
    assert audit_notification_channel(data)["system_notification_verified"] is True
    for field in ("shown", "trusted_click"):
        result = audit_notification_channel({**data, field: invalid}, dom_toast_clicked=True)
        assert result[field] == 0 and not result["system_notification_verified"]


@pytest.fixture
def pack():
    return discover_packs()["demo-webapp"]


@pytest.mark.parametrize(
    "instruction",
    [
        "只读核验撤单后库存回补与积分流水是否符合规则。",
        "核验首页连通性并确认全部会员退款没有重复",
        "Check that the reserved ticket was issued exactly once.",
    ],
)
def test_baseline_cannot_sign_an_unmapped_goal(db_session, pack, instruction, tmp_path, monkeypatch):
    calls = []

    def ping(req):
        calls.append(req.url)
        return httpx.Response(
            200, headers={"X-Content-Type-Options": "nosniff", "Strict-Transport-Security": "max-age=100"}
        )

    monkeypatch.setattr(ai_client, "resolve_config", lambda *_a, **_kw: None)
    runner = build_react_runner(
        db_session,
        1,
        run_id="test",
        artifacts_root=tmp_path,
        http_client_factory=lambda t: httpx.Client(transport=httpx.MockTransport(ping)),
    )
    goal = SubGoalSpec(sub_goal_id="a", title=instruction, mode="react_subgoal", target_ref="react:bounded_readonly")
    assert asyncio.run(runner(pack, goal))["outcome"] == "BLOCKED"
    assert not calls


def test_no_learning_from_probes():
    payload = {
        "report": {
            "sub_goal_results": [
                {"outcome": "PASS", "title": "检查退款", "evidence": {"summary": {"mode": "deterministic_baseline"}}}
            ]
        }
    }
    assert not derive_run_feedback_candidates(payload, pack_slug="retail")


def test_evidence_ids_and_payloads_survive_repeated_names(tmp_path):
    a, b = ArtifactRecorder("run-first", tmp_path), ArtifactRecorder("run-second", tmp_path)
    items = [rec.save_bytes("step", "image.png", "shot", "image/png", bytes([i])) for i, rec in enumerate([a, a, b])]
    assert len({row["id"] for row in items}) == 3
    from pathlib import Path

    assert [Path(row["path"]).read_bytes()[0] for row in items] == [0, 1, 2]


@pytest.mark.parametrize("claimed", ["PASS", "FAIL"])
def test_read_does_not_establish_an_arbitrary_verdict(db_session, pack, tmp_path, monkeypatch, claimed):
    turns = iter(
        [
            {"action": "call_readonly_api", "args": {"path": "/record/123"}},
            {"action": "finish", "args": {"verdict": claimed, "summary": "已证明全链路"}},
        ]
    )
    monkeypatch.setattr(ai_client, "chat_completions_full", lambda *_a, **_kw: {"content": json.dumps(next(turns))})
    result = react_agent.run_react_qa_session(
        db_session,
        1,
        pack,
        run_id="read",
        artifacts_root=tmp_path,
        instruction="按规则检查记录 123 对应的所有关联交易是否重复",
        http_client_factory=lambda t: httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"id": "123", "state": "DONE"}))
        ),
    )
    assert result.outcome == "BLOCKED"
    assert "已证明全链路" not in result.summary["agent_summary"]


def test_corrupted_or_ambiguous_artifacts_are_not_served(tmp_path, db_session, monkeypatch):
    from app.models.qa_governance import QaOrchestrationSessionRecord
    from app.qa_agent.engine import runtime

    monkeypatch.setattr(runtime, "default_artifacts_root", lambda: tmp_path)
    row = QaOrchestrationSessionRecord(project_id=1, session_id="run", pack_slug="demo-webapp")
    db_session.add(row)
    rec = ArtifactRecorder("run", tmp_path)
    a = rec.save_bytes("s1", "a.png", "shot", "image/png", b"a")
    b = rec.save_bytes("s2", "b.png", "shot", "image/png", b"b")
    row.session_json = {"artifacts": [a, {**b, "id": a["id"]}]}
    db_session.commit()
    rt = AgentRuntime()
    snapshot = rt.get_run_snapshot(db_session, project_id=1, run_id="run")
    assert "path" not in snapshot["artifacts"][0] and "path" not in snapshot["session"]["artifacts"][0]
    assert snapshot["artifacts"][0]["sha256"] == a["sha256"]
    assert a["path"] == row.session_json["artifacts"][0]["path"]
    with pytest.raises(APIException, match="ARTIFACT_AMBIGUOUS"):
        rt.get_run_artifact_file(db_session, project_id=1, run_id="run", artifact_id=a["id"])
    row.session_json = {"artifacts": [{**b, "path": a["path"]}]}
    db_session.commit()
    with pytest.raises(APIException, match="ARTIFACT_INTEGRITY"):
        rt.get_run_artifact_file(db_session, project_id=1, run_id="run", artifact_id=b["id"])


@pytest.mark.parametrize(
    ("question", "expected", "hosts"),
    [
        ("检查首页连通性", "PASS", ["app.example.test"]),
        ("检查首页安全头", "FAIL", ["app.example.test"]),
        ("检查API连通性", "FAIL", ["api.example.test"]),
        ("检查首页和接口连通性", "FAIL", ["api.example.test", "app.example.test"]),
        ("检查首页是否泄露敏感信息", "BLOCKED", []),
        ("检查首页连通性并核验退款", "BLOCKED", []),
    ],
)
def test_entrance_and_requested_obligations_are_explicit(question, expected, hosts, pack, db_session, monkeypatch):
    calls = []

    def fetch(req):
        calls.append(req.url.host)
        return httpx.Response(200 if req.url.host == "app.example.test" else 503, text="OK")

    monkeypatch.setattr(ai_client, "resolve_config", lambda *_a, **_kw: None)
    run = build_react_runner(
        db_session, 1, run_id="scope", http_client_factory=lambda _: httpx.Client(transport=httpx.MockTransport(fetch))
    )
    goal = SubGoalSpec(sub_goal_id="a", title=question, mode="react_subgoal", target_ref="react:bounded_readonly")
    out = asyncio.run(run(pack, goal))
    assert calls == hosts, out
    assert out["outcome"] == expected, out
    if expected == "PASS":
        assert len(out["assertions"]) == 1


def test_missing_requested_site_cannot_fall_back_to_the_api(pack):
    from app.qa_agent.engine.probes import probe

    pack = pack.model_copy(deep=True)
    pack.environments["test"].web_url = ""
    result = probe(pack, "test", "首页连通性", lambda _: pytest.fail("must not probe API"), lambda *_a: None, False)
    assert result["outcome"] == "BLOCKED"
    assert "web_url" in result["reason"]
