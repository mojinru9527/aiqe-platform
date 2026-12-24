"""Structured Evaluation Suite & Same-Version 3-Way Incremental Diff (Rev 1 -> Rev 2).

Capabilities (100% project-agnostic):
1. Builds structured `EvalSuiteRevision` with a Requirement Coverage Reconciliation Table
   (`covered_points / total_points`) and auto-injected adversarial playbook cases.
2. Computes same-version 3-way incremental diff (`Rev 1 -> Rev 2`) when requirements or PR files
   change mid-sprint, classifying every case into:
   - `UNCHANGED` (inherits prior PASS status & evidence)
   - `MODIFIED` (shows old oracle -> new oracle diff, auto-marked `STALE_NEED_RETEST`)
   - `ADDED` (newly generated cases)
   - `DEPRECATED` (cancelled requirements archived; never blocks release sign-off)
3. One-click execution scope selector: `incremental` (modified + added + stale) vs `full` (all active).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.qa_agent.adversarial_playbooks import match_adversarial_playbooks
from app.qa_agent.pack_loader import stable_digest

CaseDiffStatus = Literal["UNCHANGED", "MODIFIED", "ADDED", "DEPRECATED"]
CaseExecStatus = Literal[
    "NOT_RUN",
    "PASS",
    "FAIL",
    "BLOCKED",
    "STALE_NEED_RETEST",
    "DEPRECATED",
    "PENDING_BACKEND",
    "MANUAL_PASS",
    "MANUAL_FAIL",
]
CaseDimension = Literal["functional", "security", "concurrency", "i18n", "input_boundary", "resilience", "media", "rate_limit"]
RequirementDevStatus = Literal["READY", "IN_DEVELOPMENT", "BLOCKED"]
EvidenceSource = Literal["AUTO", "MANUAL", "NONE"]
ReviewStatus = Literal["DRAFT", "REVIEWED_FROZEN"]


class RequirementPoint(BaseModel):
    point_id: str
    text: str
    priority: Literal["P0", "P1", "P2"] = "P1"
    dev_status: RequirementDevStatus = "READY"
    targets: list[str] = Field(default_factory=lambda: ["web", "api"])
    expected_oracle: dict[str, Any] = Field(default_factory=dict)


class EvalCaseItem(BaseModel):
    case_id: str
    dimension: CaseDimension = "functional"
    priority: Literal["P0", "P1", "P2"] = "P1"
    title: str
    preconditions: str = ""
    steps: list[str] = Field(default_factory=list)
    oracle: dict[str, Any] = Field(default_factory=dict)
    playbook_id: str = ""
    requirement_ref: str = ""
    status: CaseExecStatus = "NOT_RUN"
    diff_status: CaseDiffStatus = "ADDED"
    previous_oracle: dict[str, Any] | None = None
    inherited_evidence: dict[str, Any] | None = None
    evidence_source: EvidenceSource = "NONE"
    evidence_note: str = ""
    screenshot_ref: str = ""
    root_cause_card: dict[str, Any] | None = None
    execution_history: list[dict[str, Any]] = Field(default_factory=list)
    blocks_release: bool = True


class CoverageReconciliation(BaseModel):
    total_points: int
    covered_points: int
    coverage_rate: float
    uncovered_point_ids: list[str] = Field(default_factory=list)
    point_to_case_ids: dict[str, list[str]] = Field(default_factory=dict)


class EvalSuiteRevision(BaseModel):
    pack_slug: str
    version_code: str
    revision: int = Field(ge=1)
    title: str = ""
    requirement_points: list[RequirementPoint] = Field(default_factory=list)
    selected_playbooks: list[str] = Field(default_factory=list)
    cases: list[EvalCaseItem] = Field(default_factory=list)
    coverage: CoverageReconciliation
    diff_summary: dict[str, int] = Field(default_factory=dict)
    review_status: ReviewStatus = "DRAFT"
    reviewed_by: str = ""
    reviewed_at: str | None = None
    review_note: str = ""
    rounds_summary: list[dict[str, Any]] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    revision_proof: str = ""


_SPLIT_LINE_RE = re.compile(r"[\n;；]+")
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:\d+[.)、]|[•\-*])\s*")
_P0_HINT_RE = re.compile(r"(登录|鉴权|权限|越权|隔离|串号|支付|退款|安全|崩溃|主流程|auth|login|security|isolation|pay|critical)", re.I)
_IN_DEV_HINT_RE = re.compile(r"(开发中|未提测|待后端|待联调|待实现|尚未部署|WIP|in[\s_-]?development|pending[\s_-]?backend)", re.I)


def parse_requirement_points(raw_requirements: str | Sequence[dict[str, Any] | RequirementPoint]) -> list[RequirementPoint]:
    """Normalize plain-text or structured requirements into deterministic `RequirementPoint`s."""
    if not isinstance(raw_requirements, str):
        pts: list[RequirementPoint] = []
        for idx, item in enumerate(raw_requirements, start=1):
            if isinstance(item, RequirementPoint):
                pts.append(item.model_copy(deep=True))
            elif isinstance(item, dict):
                pid = str(item.get("point_id") or f"REQ-{idx:02d}").strip()
                txt = str(item.get("text") or "").strip()
                if not txt:
                    continue
                prio = str(item.get("priority") or ("P0" if _P0_HINT_RE.search(txt) else "P1"))
                if prio not in ("P0", "P1", "P2"):
                    prio = "P1"
                oracle = item.get("expected_oracle") if isinstance(item.get("expected_oracle"), dict) else {}
                if not oracle:
                    oracle = {"expected_behavior": txt}
                raw_dev = str(item.get("dev_status") or ("IN_DEVELOPMENT" if _IN_DEV_HINT_RE.search(txt) else "READY"))
                dev_status: RequirementDevStatus = raw_dev if raw_dev in ("READY", "IN_DEVELOPMENT", "BLOCKED") else "READY"  # type: ignore[assignment]
                targets = item.get("targets") if isinstance(item.get("targets"), list) and item.get("targets") else ["web", "api"]
                pts.append(
                    RequirementPoint(
                        point_id=pid,
                        text=txt,
                        priority=prio,  # type: ignore[arg-type]
                        dev_status=dev_status,
                        targets=[str(t) for t in targets],
                        expected_oracle=oracle,
                    )
                )
        return pts

    lines = [
        _BULLET_PREFIX_RE.sub("", part).strip()
        for part in _SPLIT_LINE_RE.split(raw_requirements or "")
    ]
    clean = [ln for ln in lines if len(ln) >= 2]
    points: list[RequirementPoint] = []
    for idx, text in enumerate(clean, start=1):
        prio: Literal["P0", "P1", "P2"] = "P0" if _P0_HINT_RE.search(text) else "P1"
        dev_st: RequirementDevStatus = "IN_DEVELOPMENT" if _IN_DEV_HINT_RE.search(text) else "READY"
        points.append(
            RequirementPoint(
                point_id=f"REQ-{idx:02d}",
                text=text,
                priority=prio,
                dev_status=dev_st,
                expected_oracle={"expected_behavior": text},
            )
        )
    return points


def _compute_coverage(points: Sequence[RequirementPoint], cases: Sequence[EvalCaseItem]) -> CoverageReconciliation:
    active_cases = [c for c in cases if c.diff_status != "DEPRECATED"]
    mapping: dict[str, list[str]] = {p.point_id: [] for p in points}
    for c in active_cases:
        if c.requirement_ref and c.requirement_ref in mapping:
            mapping[c.requirement_ref].append(c.case_id)
    covered = sum(1 for ids in mapping.values() if ids)
    total = len(points)
    uncovered = [pid for pid, ids in mapping.items() if not ids]
    rate = round(covered / total, 4) if total > 0 else 1.0
    return CoverageReconciliation(
        total_points=total,
        covered_points=covered,
        coverage_rate=rate,
        uncovered_point_ids=uncovered,
        point_to_case_ids=mapping,
    )


def _seal_revision(rev: EvalSuiteRevision) -> EvalSuiteRevision:
    proof = stable_digest(rev.model_dump(mode="json", exclude={"revision_proof"}))
    return rev.model_copy(update={"revision_proof": proof})


def generate_eval_suite(
    *,
    pack_slug: str,
    version_code: str,
    requirements: str | Sequence[dict[str, Any] | RequirementPoint],
    changed_files: Sequence[str] = (),
    selected_playbooks: Sequence[str] | None = None,
    historical_retest_cases: Sequence[EvalCaseItem] = (),
    title: str = "",
) -> EvalSuiteRevision:
    """Generate Rev 1 structured eval suite with coverage reconciliation & matched playbooks."""
    points = parse_requirement_points(requirements)
    if not points and not changed_files:
        raise ValueError("At least one requirement point or changed_file is required")

    combined_text = " ".join(p.text for p in points)
    matched = match_adversarial_playbooks(combined_text, changed_files=changed_files, include_unmatched=True)
    if selected_playbooks is not None:
        chosen_ids = set(selected_playbooks)
        active_playbooks = [m.playbook for m in matched if m.playbook.playbook_id in chosen_ids]
    else:
        active_playbooks = [m.playbook for m in matched if m.recommended]

    cases: list[EvalCaseItem] = []

    # 1. Functional cases mapped 1:1 to every requirement point
    for idx, pt in enumerate(points, start=1):
        cases.append(
            EvalCaseItem(
                case_id=f"FUNC-{pt.point_id}",
                dimension="functional",
                priority=pt.priority,
                title=f"需求核验：{pt.text[:120]}",
                preconditions=f"目标环境已通过 Preflight 体检（pack={pack_slug}）",
                steps=[
                    f"准备测试前置条件并进入相关页面/接口（{pt.point_id}）",
                    f"执行核心业务操作：{pt.text[:100]}",
                    "核验响应状态、界面表现与数据一致性 Oracle",
                ],
                oracle=dict(pt.expected_oracle or {"expected_behavior": pt.text}),
                requirement_ref=pt.point_id,
                status="NOT_RUN",
                diff_status="ADDED",
                blocks_release=pt.priority in ("P0", "P1"),
            )
        )

    # 2. Adversarial playbook cases
    for pb in active_playbooks:
        for chk in pb.checks:
            cases.append(
                EvalCaseItem(
                    case_id=f"PB-{chk.check_id}",
                    dimension=pb.category,
                    priority=chk.severity,
                    title=chk.title,
                    preconditions=f"启用对抗模式库：{pb.title}",
                    steps=[
                        f"构造对抗测试输入/上下文（{pb.playbook_id}/{chk.check_id}）",
                        "执行只读/受控探测并采集响应头、状态码与观测证据",
                        "对照机器可检 Oracle 判定是否通过",
                    ],
                    oracle=dict(chk.oracle),
                    playbook_id=pb.playbook_id,
                    requirement_ref="",
                    status="NOT_RUN",
                    diff_status="ADDED",
                    blocks_release=chk.severity in ("P0", "P1"),
                )
            )

    # 3. Historical open defect retest cases (if supplied from cross-version ledger)
    for hist in historical_retest_cases:
        cases.append(hist.model_copy(deep=True))

    coverage = _compute_coverage(points, cases)
    rev = EvalSuiteRevision(
        pack_slug=pack_slug,
        version_code=version_code,
        revision=1,
        title=title or f"{version_code} Rev 1 评测集",
        requirement_points=points,
        selected_playbooks=[pb.playbook_id for pb in active_playbooks],
        cases=cases,
        coverage=coverage,
        diff_summary={"UNCHANGED": 0, "MODIFIED": 0, "ADDED": len(cases), "DEPRECATED": 0},
    )
    return _seal_revision(rev)


def diff_eval_revisions(
    previous: EvalSuiteRevision,
    new_requirements: str | Sequence[dict[str, Any] | RequirementPoint],
    *,
    changed_files: Sequence[str] = (),
    selected_playbooks: Sequence[str] | None = None,
) -> EvalSuiteRevision:
    """Compute same-version 3-way incremental diff (`Rev N -> Rev N+1`)."""
    new_points = parse_requirement_points(new_requirements)
    new_by_id = {p.point_id: p for p in new_points}
    prev_cases_by_req = {c.requirement_ref: c for c in previous.cases if c.requirement_ref}
    prev_cases_by_id = {c.case_id: c for c in previous.cases}

    merged_cases: list[EvalCaseItem] = []

    # 1. Reconcile requirement-backed functional cases (3-way: UNCHANGED / MODIFIED / ADDED / DEPRECATED)
    for pt in new_points:
        prev_case = prev_cases_by_req.get(pt.point_id)
        new_oracle = dict(pt.expected_oracle or {"expected_behavior": pt.text})
        if prev_case is None:
            merged_cases.append(
                EvalCaseItem(
                    case_id=f"FUNC-{pt.point_id}",
                    dimension="functional",
                    priority=pt.priority,
                    title=f"需求核验：{pt.text[:120]}",
                    preconditions=f"目标环境已通过 Preflight 体检（pack={previous.pack_slug}）",
                    steps=[
                        f"准备测试前置条件并进入相关页面/接口（{pt.point_id}）",
                        f"执行核心业务操作：{pt.text[:100]}",
                        "核验响应状态、界面表现与数据一致性 Oracle",
                    ],
                    oracle=new_oracle,
                    requirement_ref=pt.point_id,
                    status="NOT_RUN",
                    diff_status="ADDED",
                    blocks_release=pt.priority in ("P0", "P1"),
                )
            )
        elif prev_case.oracle == new_oracle and prev_case.priority == pt.priority:
            # UNCHANGED: inherit previous PASS / MANUAL_PASS & evidence cleanly!
            inherited_status: CaseExecStatus = (
                prev_case.status if prev_case.status in ("PASS", "MANUAL_PASS") else prev_case.status
            )
            merged_cases.append(
                prev_case.model_copy(
                    update={
                        "diff_status": "UNCHANGED",
                        "status": inherited_status,
                        "previous_oracle": None,
                        "blocks_release": pt.priority in ("P0", "P1"),
                    }
                )
            )
        else:
            # MODIFIED: preserve old oracle for diff display & force STALE_NEED_RETEST!
            merged_cases.append(
                prev_case.model_copy(
                    update={
                        "priority": pt.priority,
                        "title": f"需求核验：{pt.text[:120]}",
                        "oracle": new_oracle,
                        "previous_oracle": dict(prev_case.oracle),
                        "diff_status": "MODIFIED",
                        "status": "STALE_NEED_RETEST",
                        "inherited_evidence": None,
                        "blocks_release": pt.priority in ("P0", "P1"),
                    }
                )
            )

    # Deprecated requirements (present in Rev N, absent in Rev N+1) -> archived & non-blocking
    for req_id, prev_case in prev_cases_by_req.items():
        if req_id not in new_by_id:
            merged_cases.append(
                prev_case.model_copy(
                    update={
                        "diff_status": "DEPRECATED",
                        "status": "DEPRECATED",
                        "blocks_release": False,
                    }
                )
            )

    # 2. Reconcile playbook cases
    eff_playbooks = list(selected_playbooks) if selected_playbooks is not None else list(previous.selected_playbooks)
    if changed_files:
        for m in match_adversarial_playbooks(" ".join(changed_files), changed_files=changed_files, include_unmatched=False):
            if m.matched_score > 0 and m.playbook.playbook_id not in eff_playbooks:
                eff_playbooks.append(m.playbook.playbook_id)

    all_matched = {m.playbook.playbook_id: m.playbook for m in match_adversarial_playbooks("", include_unmatched=True)}
    active_pb_case_ids: set[str] = set()
    for pb_id in eff_playbooks:
        pb = all_matched.get(pb_id)
        if pb is None:
            continue
        for chk in pb.checks:
            cid = f"PB-{chk.check_id}"
            active_pb_case_ids.add(cid)
            prev_pb = prev_cases_by_id.get(cid)
            if prev_pb is not None:
                merged_cases.append(
                    prev_pb.model_copy(
                        update={
                            "diff_status": "UNCHANGED",
                            "previous_oracle": None,
                        }
                    )
                )
            else:
                merged_cases.append(
                    EvalCaseItem(
                        case_id=cid,
                        dimension=pb.category,
                        priority=chk.severity,
                        title=chk.title,
                        preconditions=f"启用对抗模式库：{pb.title}",
                        steps=[
                            f"构造对抗测试上下文（{pb.playbook_id}/{chk.check_id}）",
                            "执行探测并核验机器可检 Oracle",
                        ],
                        oracle=dict(chk.oracle),
                        playbook_id=pb.playbook_id,
                        status="NOT_RUN",
                        diff_status="ADDED",
                        blocks_release=chk.severity in ("P0", "P1"),
                    )
                )

    for prev_case in previous.cases:
        if prev_case.playbook_id and prev_case.case_id not in active_pb_case_ids:
            merged_cases.append(
                prev_case.model_copy(
                    update={"diff_status": "DEPRECATED", "status": "DEPRECATED", "blocks_release": False}
                )
            )

    counts = {"UNCHANGED": 0, "MODIFIED": 0, "ADDED": 0, "DEPRECATED": 0}
    for c in merged_cases:
        counts[c.diff_status] = counts.get(c.diff_status, 0) + 1

    rev_next = EvalSuiteRevision(
        pack_slug=previous.pack_slug,
        version_code=previous.version_code,
        revision=previous.revision + 1,
        title=f"{previous.version_code} Rev {previous.revision + 1} 增量修订评测集",
        requirement_points=new_points,
        selected_playbooks=eff_playbooks,
        cases=merged_cases,
        coverage=_compute_coverage(new_points, merged_cases),
        diff_summary=counts,
        review_status="DRAFT",
        rounds_summary=list(previous.rounds_summary),
    )
    return _seal_revision(rev_next)


def select_execution_scope(
    revision: EvalSuiteRevision,
    *,
    mode: Literal["incremental", "full"] = "incremental",
) -> dict[str, Any]:
    """Select cases to run for 'incremental' (changed+added+stale) vs 'full' (all non-deprecated)."""
    if mode == "full":
        selected = [c for c in revision.cases if c.diff_status != "DEPRECATED"]
    else:
        selected = [
            c
            for c in revision.cases
            if (
                c.diff_status in ("MODIFIED", "ADDED")
                or c.status in ("STALE_NEED_RETEST", "FAIL", "MANUAL_FAIL", "NOT_RUN", "PENDING_BACKEND")
            )
            and c.diff_status != "DEPRECATED"
        ]
    skipped_inherited = [
        c.case_id
        for c in revision.cases
        if c.diff_status == "UNCHANGED" and c.status in ("PASS", "MANUAL_PASS") and c not in selected
    ]
    deprecated = [c.case_id for c in revision.cases if c.diff_status == "DEPRECATED"]
    return {
        "mode": mode,
        "revision": revision.revision,
        "selected_count": len(selected),
        "selected_case_ids": [c.case_id for c in selected],
        "inherited_pass_skipped_ids": skipped_inherited,
        "deprecated_archived_ids": deprecated,
    }
