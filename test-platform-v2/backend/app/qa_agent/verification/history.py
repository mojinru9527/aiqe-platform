"""Track comparable failures across finished runs. Missing evidence never proves recovery."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.qa_agent import QaAgentRun
from app.qa_agent.pack_loader import stable_digest

_LABELS = {
    "new": "新增",
    "ongoing": "持续",
    "reopened": "复现",
    "recovered": "已恢复",
    "unverified": "未复核",
}
Sample = tuple[tuple[str, ...], str, str]


def _matrix(row: dict[str, Any]) -> Iterable[Sample]:
    key = (str(row.get("site_key", "")), str(row.get("node", "")), str(row.get("locale", "")))
    if not all(key):
        return
    name = " / ".join(key)
    status = row.get("http_status")
    ok = type(status) is int and 200 <= status < 300
    yield (*key, "http"), name + " · 页面请求", "PASS" if ok else "FAIL"
    if not ok:
        return
    iframe = row.get("undefined_iframe")
    rtl = row.get("rtl_ok")
    if row.get("status") == "FAIL" and not iframe and rtl is not False:
        yield (*key, "body"), name + " · 页面内容", "FAIL"
        return
    yield (*key, "body"), name + " · 页面内容", "PASS"
    if type(iframe) is bool:
        yield (*key, "iframe"), name + " · 无效 iframe", "FAIL" if iframe else "PASS"
    if type(rtl) is bool:
        yield (*key, "rtl"), name + " · 文字方向", "PASS" if rtl else "FAIL"


def _samples(cases: list[dict[str, Any]]) -> Iterable[Sample]:
    for case in cases:
        detail = case.get("detail") or {}
        cid = str(case.get("case_id", ""))
        if case.get("kind") == "matrix_patrol":
            for row in detail.get("rows") or []:
                for key, label, status in _matrix(row):
                    yield (cid, *key), label, status
        for assertion in case.get("assertions") or []:
            if assertion.get("kind") != "business_observation":
                continue
            meta = assertion.get("scope") or {}
            path = str(assertion.get("path", ""))
            identity = tuple(str(meta.get(k, "")) for k in ("site", "node", "sport", "phase", "version_ref"))
            expected = str(assertion.get("expected", ""))
            system = {"web": "Web", "app": "App"}.get(str(meta.get("account_scope")))
            prefix = (system,) if system else ()
            name = " / ".join(filter(None, [*prefix, *identity[:4], path, expected]))
            yield (cid, *prefix, *identity, path, str(assertion.get("role", "")), expected), name, assertion["status"]


def summarize(
    run_id: str,
    cases: list[dict[str, Any]],
    previous: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    grouped: dict[str, tuple[str, set[str]]] = {}
    for identity, label, status in _samples(cases):
        grouped.setdefault(stable_digest(identity)[:24], (label, set()))[1].add(status)
    ledger = {k: dict(v) for k, v in previous.items()}
    changes = []
    for key in sorted(set(grouped) | set(ledger)):
        old = ledger.get(key, {})
        label, states = grouped.get(key, (old.get("label", ""), set()))
        if "FAIL" in states:
            state = "new" if not old else ("ongoing" if old["open"] else "reopened")
            ledger[key] = {
                "label": label,
                "open": True,
                "occurrences": old.get("occurrences", 0) + 1,
                "first_run_id": old.get("first_run_id", run_id),
                "last_failure_id": run_id,
            }
        elif old.get("open"):
            state = "recovered" if states == {"PASS"} else "unverified"
            ledger[key]["open"] = state != "recovered"
        else:
            continue
        changes.append({"key": key, **ledger[key], "state": state, "state_label": _LABELS[state]})
    return changes, ledger


def record_history(db: Session, row: QaAgentRun) -> None:
    summary = row.summary_json or {}
    if row.status != "COMPLETED" or not (
        summary.get("goal_suites") or any(c.get("kind") == "matrix_patrol" for c in row.cases_json or [])
    ):
        return
    # Include the actual sampled article and node mapping, even when the user did not supply an id.
    matrix_scope = (summary.get("planned_scope") or {}).get("matrix_scope")
    scope = stable_digest(
        [
            summary.get("evidence_mode"),
            summary.get("targets"),
            summary.get("verification_version"),
            row.environment,
            *([matrix_scope] if matrix_scope else []),
        ]
    )
    previous = (
        db.scalar(
            select(QaAgentRun.summary_json)
            .where(
                QaAgentRun.project_id == row.project_id,
                QaAgentRun.pack_slug == row.pack_slug,
                QaAgentRun.suite_id == row.suite_id,
                QaAgentRun.environment == row.environment,
                QaAgentRun.status == "COMPLETED",
                QaAgentRun.id != row.id,
                QaAgentRun.summary_json["_issue_scope"].as_string() == scope,
            )
            .order_by(QaAgentRun.finished_at.desc(), QaAgentRun.id.desc())
            .limit(1)
        )
        or {}
    )
    changes, ledger = summarize(row.id, row.cases_json or [], previous.get("_issue_ledger") or {})
    row.summary_json = {**summary, "_issue_scope": scope, "_issue_ledger": ledger, "issue_history": changes}


def recurring_matrix_key(run: dict[str, Any]) -> str:
    """Never suppress partial results, credentials issues or a changed set of failed observations."""
    summary = run.get("summary") or {}
    cases = run.get("cases") or []
    issues = summary.get("issue_history") or []
    if (
        run.get("outcome") != "FAIL"
        or not cases
        or not issues
        or run.get("blocked_cases")
        or any(c.get("kind") != "matrix_patrol" for c in cases)
        or any(i["state"] not in {"new", "ongoing", "reopened"} for i in issues)
        or any(not (c.get("detail") or {}).get("rows") for c in cases)
    ):
        return ""
    return stable_digest([summary.get("spec_digest"), summary.get("evidence_mode"), sorted(i["key"] for i in issues)])


def report_lines(run: dict[str, Any]) -> list[str]:
    summary = run.get("summary") or {}
    lines = []
    if summary.get("goal_suites"):
        mode = "模拟回放，仅验证规则" if summary.get("evidence_mode") == "replay" else "Test5 本轮观察"
        lines += ["", f"## 多端核验（{mode}）", ""]
    for case in run.get("cases") or []:
        target = (case.get("detail") or {}).get("target") or {}
        if target.get("news_id"):
            nodes = "、".join(target.get("nodes", [])) or "未勾选"
            lines += [f"- 后台资讯 `{target['news_id']}` · 球类 {target['sport']} · 上线网站 {nodes}"]
        for a in case.get("assertions") or []:
            if a.get("kind") != "business_observation":
                continue
            scope = a.get("scope") or {}
            where = " / ".join(str(scope[k]) for k in ("site", "node", "sport", "phase") if scope.get(k))
            if "sport_match" in scope and "node_selected" in scope:
                where += " · " + ("球类相符" if scope["sport_match"] else "球类不符")
                where += " · " + ("已勾选" if scope["node_selected"] else "未勾选")
            lines.append(
                f"- **{a['status']}** {case['case_id']} / {a['path']} {where} · {a['expected']} · "
                f"{a['actual']} · `{a['ref']}`"
            )
    if summary.get("issue_history"):
        lines += ["", "## 回归变化", ""]
        for item in summary["issue_history"]:
            lines.append(f"- {item['state_label']} · {item['label']} · 累计 {item['occurrences']} 次")
    return lines
