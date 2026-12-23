"""Controlled Self-Heal Patch Approval Workflow & Historical Release Governance (100% project-agnostic).

Provides Senior QA Engineer sign-off governance:
1. Auditable human approval workflow for `SelectorPatchProposal` (`PENDING_REVIEW` -> `APPROVED` / `REJECTED`),
   with structured `ui_map.yaml` patch export and zero automatic disk mutation (`auto_mutated_disk=False`).
2. Cross-run trend comparison (pass rate delta, flaky trend, new/known/resolved defect fingerprints).
3. Fail-closed release gate decision (`GO` / `NO_GO` / `NEEDS_INFO`) with blocking gates, advisories,
   concise Markdown sign-off brief, and SHA256 `decision_proof`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.qa_agent.change_impact import ChangeImpactReport
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.repro_pack import compute_defect_fingerprint

PatchReviewStatus = Literal["PENDING_REVIEW", "APPROVED", "REJECTED"]
ReleaseVerdict = Literal["GO", "NO_GO", "NEEDS_INFO"]
FlakyTrend = Literal["IMPROVING", "STABLE", "DEGRADING", "NO_BASELINE"]


class PatchReviewRecord(BaseModel):
    """Auditable review record for a runtime self-heal selector proposal."""

    proposal_id: str
    pack_slug: str
    session_id: str
    status: PatchReviewStatus = "PENDING_REVIEW"
    page_ref: str = ""
    control_ref: str = ""
    step_title: str = ""
    old_selector: str
    new_selector: str
    source: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reviewer: str = ""
    review_note: str = ""
    reviewed_at: str = ""
    auto_mutated_disk: bool = False
    patch_diff: dict[str, Any] = Field(default_factory=dict)
    audit_history: list[dict[str, Any]] = Field(default_factory=list)
    audit_proof: str = ""


class ReleasePolicy(BaseModel):
    """Configurable Senior QA release gate thresholds."""

    max_flaky_rate: float = Field(default=0.20, ge=0.0, le=1.0)
    strict_self_heal: bool = False
    block_on_uncovered_critical_change: bool = True


class TrendSummary(BaseModel):
    """Cross-run quality and defect fingerprint trends."""

    history_runs_compared: int = 0
    pass_rate_current: float = 0.0
    pass_rate_baseline: float | None = None
    pass_rate_delta: float | None = None
    flaky_rate_current: float = 0.0
    flaky_rate_baseline: float | None = None
    flaky_trend: FlakyTrend = "NO_BASELINE"
    new_defect_fingerprints: list[str] = Field(default_factory=list)
    known_defect_fingerprints: list[str] = Field(default_factory=list)
    resolved_defect_fingerprints: list[str] = Field(default_factory=list)


class ReleaseDecisionReport(BaseModel):
    """Sealed Senior QA Engineer release gate decision."""

    session_id: str
    pack_slug: str
    environment: str = "test"
    release_verdict: ReleaseVerdict
    blocking_gates: list[str] = Field(default_factory=list)
    advisories: list[str] = Field(default_factory=list)
    trend: TrendSummary
    self_heal_summary: dict[str, Any] = Field(default_factory=dict)
    circuit_breaker_tripped: bool = False
    teardown_failures: int = 0
    markdown_summary: str = ""
    decision_proof: str = ""


def _seal_patch_record(record: PatchReviewRecord) -> PatchReviewRecord:
    canonical = {
        "proposal_id": record.proposal_id,
        "pack_slug": record.pack_slug,
        "session_id": record.session_id,
        "status": record.status,
        "page_ref": record.page_ref,
        "control_ref": record.control_ref,
        "old_selector": record.old_selector,
        "new_selector": record.new_selector,
        "reviewer": record.reviewer,
        "reviewed_at": record.reviewed_at,
        "auto_mutated_disk": False,
    }
    return record.model_copy(update={"auto_mutated_disk": False, "audit_proof": stable_digest(canonical)})


def extract_patch_records_from_report(session_report: dict[str, Any]) -> list[PatchReviewRecord]:
    """Extract normalized `PENDING_REVIEW` patch records from a completed session report."""
    pack_slug = str(session_report.get("pack_slug") or "")
    session_id = str(session_report.get("session_id") or "")
    resilience = session_report.get("resilience") if isinstance(session_report.get("resilience"), dict) else {}
    events = resilience.get("self_heal_events") or []

    records: list[PatchReviewRecord] = []
    seen_ids: set[str] = set()
    for ev in events:
        if not isinstance(ev, dict):
            continue
        old_sel = str(ev.get("old_selector") or "").strip()
        new_sel = str(ev.get("new_selector") or "").strip()
        if not old_sel or not new_sel:
            continue
        pid = str(ev.get("proposal_id") or "").strip()
        if not pid:
            pid = f"heal-{stable_digest([pack_slug, session_id, old_sel, new_sel])[:12]}"
        if pid in seen_ids:
            continue
        seen_ids.add(pid)
        page_ref = str(ev.get("page_ref") or "")
        control_ref = str(ev.get("control_ref") or "")
        conf = float(ev.get("confidence") or 0.0)
        conf = max(0.0, min(1.0, conf))
        rec = PatchReviewRecord(
            proposal_id=pid,
            pack_slug=pack_slug,
            session_id=session_id,
            status="PENDING_REVIEW",
            page_ref=page_ref,
            control_ref=control_ref,
            step_title=str(ev.get("step_title") or ""),
            old_selector=old_sel,
            new_selector=new_sel,
            source=str(ev.get("source") or ""),
            confidence=round(conf, 4),
            auto_mutated_disk=False,
            patch_diff={
                "target_file": "ui_map.yaml",
                "page_ref": page_ref,
                "control_ref": control_ref,
                "before_selector": old_sel,
                "after_selector": new_sel,
                "auto_mutated_disk": False,
            },
            audit_history=[
                {
                    "event": "REGISTERED_PENDING_REVIEW",
                    "session_id": session_id,
                    "timestamp": datetime.now(UTC).isoformat(),
                }
            ],
        )
        records.append(_seal_patch_record(rec))
    return records


def apply_patch_review_decision(
    record: PatchReviewRecord,
    *,
    decision: Literal["APPROVED", "REJECTED"],
    reviewer: str,
    note: str = "",
) -> PatchReviewRecord:
    """Transition a self-heal patch proposal to APPROVED or REJECTED with fail-closed audit."""
    clean_reviewer = (reviewer or "").strip()
    if not clean_reviewer:
        raise ValueError("reviewer must be non-empty")
    if decision not in ("APPROVED", "REJECTED"):
        raise ValueError("decision must be APPROVED or REJECTED")
    if record.status != "PENDING_REVIEW" and record.status != decision:
        raise ValueError(
            f"Patch proposal {record.proposal_id} is already finalized as {record.status}; "
            f"conflicting transition to {decision} is forbidden"
        )

    now = datetime.now(UTC).isoformat()
    updated = record.model_copy(deep=True)
    updated.status = decision
    updated.reviewer = clean_reviewer
    updated.review_note = (note or "").strip()
    updated.reviewed_at = now
    updated.auto_mutated_disk = False
    updated.audit_history.append(
        {
            "event": f"REVIEWED_{decision}",
            "reviewer": clean_reviewer,
            "note": updated.review_note,
            "timestamp": now,
        }
    )
    return _seal_patch_record(updated)


def export_approved_ui_map_patch_bundle(
    pack_slug: str,
    records: Sequence[PatchReviewRecord],
) -> dict[str, Any]:
    """Export ONLY human-APPROVED selector patches as a reviewable `ui_map.yaml` patch bundle."""
    approved = [
        r for r in records if r.status == "APPROVED" and r.pack_slug == pack_slug
    ]
    yaml_lines = [
        f"# Approved ui_map.yaml selector patches for pack: {pack_slug}",
        "# Generated by AIQE Senior QA Agent (manual apply required; auto_mutated_disk=false)",
        "pages:",
    ]
    grouped: dict[str, list[PatchReviewRecord]] = {}
    patches: list[dict[str, Any]] = []
    for rec in approved:
        page_key = rec.page_ref or "unassigned_page"
        ctrl_key = rec.control_ref or rec.proposal_id
        grouped.setdefault(page_key, []).append(rec)
        patches.append(
            {
                "proposal_id": rec.proposal_id,
                "page_ref": page_key,
                "control_ref": ctrl_key,
                "old_selector": rec.old_selector,
                "new_selector": rec.new_selector,
                "reviewer": rec.reviewer,
                "reviewed_at": rec.reviewed_at,
                "audit_proof": rec.audit_proof,
            }
        )

    for page_key, page_records in grouped.items():
        yaml_lines.append(f"  {page_key}:")
        yaml_lines.append("    controls:")
        for rec in page_records:
            ctrl_key = rec.control_ref or rec.proposal_id
            yaml_lines.extend(
                [
                    f"      {ctrl_key}:",
                    f"        # replaced: {rec.old_selector}",
                    f"        # approved_by: {rec.reviewer} ({rec.proposal_id})",
                    f"        selector: {rec.new_selector!r}",
                ]
            )

    payload: dict[str, Any] = {
        "schema_version": "ui_map_patch_bundle/v1",
        "pack_slug": pack_slug,
        "approved_count": len(patches),
        "auto_mutated_disk": False,
        "patches": patches,
        "yaml_snippet": "\n".join(yaml_lines) + "\n" if patches else "",
    }
    payload["bundle_proof"] = stable_digest(payload)
    return payload


def _extract_report_fingerprints(report: dict[str, Any]) -> set[str]:
    pack_slug = str(report.get("pack_slug") or "")
    fps: set[str] = set()
    for item in report.get("findings") or []:
        if not isinstance(item, dict):
            continue
        fp = str(item.get("fingerprint") or "").strip().lower()
        if not fp:
            fp = compute_defect_fingerprint(
                pack_slug=pack_slug,
                target_ref=str(item.get("target_ref") or ""),
                sub_goal_id=str(item.get("sub_goal_id") or ""),
                outcome=str(item.get("outcome") or "FAIL"),
                reason=str(item.get("reason") or ""),
                summary=str(item.get("summary") or ""),
            )
        fps.add(fp)
    return fps


def _report_pass_and_flaky_rates(report: dict[str, Any]) -> tuple[float, float]:
    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    total = int(summary.get("total_sub_goals") or 0)
    passed = int(summary.get("passed") or 0)
    resilience = report.get("resilience") if isinstance(report.get("resilience"), dict) else {}
    flaky_events = resilience.get("flaky_events") or []

    # Count total executed steps if available for flaky denominator; fallback to total sub-goals
    step_count = 0
    for goal in report.get("sub_goal_results") or []:
        if not isinstance(goal, dict):
            continue
        ev = goal.get("evidence") if isinstance(goal.get("evidence"), dict) else {}
        clients = ev.get("clients") if isinstance(ev.get("clients"), dict) else None
        containers = list(clients.values()) if clients else [ev]
        for c in containers:
            if isinstance(c, dict) and isinstance(c.get("steps"), list):
                step_count += len(c["steps"])

    pass_rate = round(passed / total, 4) if total > 0 else 0.0
    flaky_denom = max(1, step_count or total)
    flaky_rate = round(min(1.0, len(flaky_events) / flaky_denom), 4) if (step_count or total) > 0 else 0.0
    return pass_rate, flaky_rate


def evaluate_release_readiness(
    session_report: dict[str, Any],
    *,
    historical_reports: Sequence[dict[str, Any]] = (),
    patch_reviews: Sequence[PatchReviewRecord] = (),
    change_impact: ChangeImpactReport | None = None,
    policy: ReleasePolicy | None = None,
) -> ReleaseDecisionReport:
    """Evaluate Senior QA release readiness with historical trends, patch governance, and change coverage."""
    pol = policy or ReleasePolicy()
    session_id = str(session_report.get("session_id") or "")
    pack_slug = str(session_report.get("pack_slug") or "")
    environment = str(session_report.get("environment") or "test")

    summary = session_report.get("summary") if isinstance(session_report.get("summary"), dict) else {}
    total = int(summary.get("total_sub_goals") or 0)
    passed = int(summary.get("passed") or 0)
    failed = int(summary.get("failed") or 0)
    blocked = int(summary.get("blocked") or 0)

    sub_results = session_report.get("sub_goal_results") or []
    teardown_failures = sum(
        1 for r in sub_results if isinstance(r, dict) and r.get("teardown_verified") is False
    )

    resilience = session_report.get("resilience") if isinstance(session_report.get("resilience"), dict) else {}
    cb = resilience.get("circuit_breaker") if isinstance(resilience.get("circuit_breaker"), dict) else None
    cb_tripped = bool(cb and cb.get("state") == "OPEN")

    # Reconcile session self-heal proposals with human review records
    extracted = extract_patch_records_from_report(session_report)
    review_by_id = {r.proposal_id: r for r in patch_reviews}
    effective_reviews = [review_by_id.get(rec.proposal_id, rec) for rec in extracted]
    pending_count = sum(1 for r in effective_reviews if r.status == "PENDING_REVIEW")
    approved_count = sum(1 for r in effective_reviews if r.status == "APPROVED")
    rejected_count = sum(1 for r in effective_reviews if r.status == "REJECTED")

    # Cross-run trend computation (exclude current session to avoid self-comparison)
    prior_runs = [
        h
        for h in historical_reports
        if isinstance(h, dict) and str(h.get("session_id") or "") != session_id
    ]
    pass_curr, flaky_curr = _report_pass_and_flaky_rates(session_report)
    curr_fps = _extract_report_fingerprints(session_report)

    if prior_runs:
        prior_rates = [_report_pass_and_flaky_rates(h) for h in prior_runs]
        pass_base = round(sum(p for p, _ in prior_rates) / len(prior_rates), 4)
        flaky_base = round(sum(f for _, f in prior_rates) / len(prior_rates), 4)
        pass_delta = round(pass_curr - pass_base, 4)
        if flaky_curr > pol.max_flaky_rate or (flaky_curr - flaky_base) > 0.05:
            flaky_trend: FlakyTrend = "DEGRADING"
        elif (flaky_curr - flaky_base) < -0.05:
            flaky_trend = "IMPROVING"
        else:
            flaky_trend = "STABLE"
        hist_fps: set[str] = set()
        for h in prior_runs:
            hist_fps.update(_extract_report_fingerprints(h))
        last_fps = _extract_report_fingerprints(prior_runs[-1])
        new_fps = sorted(curr_fps - hist_fps)
        known_fps = sorted(curr_fps & hist_fps)
        resolved_fps = sorted(last_fps - curr_fps)
    else:
        pass_base = None
        flaky_base = None
        pass_delta = None
        flaky_trend = "DEGRADING" if flaky_curr > pol.max_flaky_rate else "NO_BASELINE"
        new_fps = sorted(curr_fps)
        known_fps = []
        resolved_fps = []

    trend = TrendSummary(
        history_runs_compared=len(prior_runs),
        pass_rate_current=pass_curr,
        pass_rate_baseline=pass_base,
        pass_rate_delta=pass_delta,
        flaky_rate_current=flaky_curr,
        flaky_rate_baseline=flaky_base,
        flaky_trend=flaky_trend,
        new_defect_fingerprints=new_fps,
        known_defect_fingerprints=known_fps,
        resolved_defect_fingerprints=resolved_fps,
    )

    blocking_gates: list[str] = []
    advisories: list[str] = []
    verdict: ReleaseVerdict = "GO"

    # Hard NO_GO checks
    canary_rec = session_report.get("canary_reconciliation")
    if isinstance(canary_rec, dict) and (
        canary_rec.get("status") == "RESIDUE_DETECTED" or canary_rec.get("release_blocked") is True
    ):
        blocking_gates.append("PROD_CANARY_RESIDUE_DETECTED")
        verdict = "NO_GO"
    if failed > 0:
        blocking_gates.append(f"PRODUCT_DEFECT_FAIL:{failed}")
        verdict = "NO_GO"
    if rejected_count > 0:
        blocking_gates.append(f"SELF_HEAL_PROPOSAL_REJECTED:{rejected_count}")
        verdict = "NO_GO"

    # NEEDS_INFO checks (do not override NO_GO)
    needs_info_gates: list[str] = []
    if cb_tripped:
        needs_info_gates.append("CIRCUIT_BREAKER_TRIPPED")
    if total == 0:
        needs_info_gates.append("NO_SUB_GOALS_EXECUTED")
    elif blocked > 0:
        needs_info_gates.append(f"EXECUTION_BLOCKED:{blocked}")
    if teardown_failures > 0:
        needs_info_gates.append(f"TEARDOWN_UNVERIFIED:{teardown_failures}")
    if pol.strict_self_heal and pending_count > 0:
        needs_info_gates.append(f"PENDING_SELF_HEAL_REVIEW:{pending_count}")
    if change_impact is not None:
        uncovered_crit = [u for u in change_impact.uncovered_risk_areas if "UNCOVERED_CRITICAL_RISK" in u]
        uncovered_high = [u for u in change_impact.uncovered_risk_areas if "UNCOVERED_HIGH_RISK" in u]
        if uncovered_crit and pol.block_on_uncovered_critical_change:
            needs_info_gates.append(f"UNCOVERED_CRITICAL_CHANGE_RISK:{len(uncovered_crit)}")
        if uncovered_high:
            advisories.append(f"UNCOVERED_HIGH_CHANGE_RISK:{len(uncovered_high)}")

    blocking_gates.extend(needs_info_gates)
    if verdict == "GO" and needs_info_gates:
        verdict = "NEEDS_INFO"

    # Non-blocking advisories
    if pending_count > 0 and not pol.strict_self_heal:
        advisories.append(f"PENDING_SELF_HEAL_REVIEW:{pending_count}")
    if flaky_curr > pol.max_flaky_rate or flaky_trend == "DEGRADING":
        advisories.append(f"FLAKY_RATE_ELEVATED:{flaky_curr:.2f}")
    if resolved_fps:
        advisories.append(f"RESOLVED_DEFECTS_SINCE_LAST_RUN:{len(resolved_fps)}")

    self_heal_summary = {
        "total": len(effective_reviews),
        "pending": pending_count,
        "approved": approved_count,
        "rejected": rejected_count,
        "proposals": [
            {
                "proposal_id": r.proposal_id,
                "status": r.status,
                "old_selector": r.old_selector,
                "new_selector": r.new_selector,
                "reviewer": r.reviewer,
            }
            for r in effective_reviews
        ],
    }

    trend_delta_str = (
        f" (baseline {pass_base:.0%}, delta {pass_delta:+.0%})"
        if pass_base is not None and pass_delta is not None
        else ""
    )
    md_lines = [
        f"## Senior QA Release Decision: `{verdict}`",
        f"- **Pack / Env**: `{pack_slug}` / `{environment}` (session `{session_id}`)",
        f"- **Execution**: {passed}/{total} PASS, {failed} FAIL, {blocked} BLOCKED "
        f"(teardown failures: {teardown_failures})",
        f"- **Trend ({len(prior_runs)} prior runs)**: pass_rate={pass_curr:.0%}"
        f"{trend_delta_str}, flaky={flaky_curr:.0%} ({flaky_trend})",
        f"- **Defect Fingerprints**: {len(new_fps)} new, {len(known_fps)} known, {len(resolved_fps)} resolved",
        f"- **Self-Heal Governance**: {approved_count} approved, {pending_count} pending, {rejected_count} rejected",
    ]
    if blocking_gates:
        md_lines.append(f"- **Blocking Gates**: {', '.join(blocking_gates)}")
    if advisories:
        md_lines.append(f"- **Advisories**: {', '.join(advisories)}")

    decision_payload: dict[str, Any] = {
        "session_id": session_id,
        "pack_slug": pack_slug,
        "environment": environment,
        "release_verdict": verdict,
        "blocking_gates": blocking_gates,
        "advisories": advisories,
        "trend": trend.model_dump(mode="json"),
        "self_heal_summary": self_heal_summary,
        "circuit_breaker_tripped": cb_tripped,
        "teardown_failures": teardown_failures,
        "markdown_summary": "\n".join(md_lines),
    }
    return ReleaseDecisionReport(
        **decision_payload,
        decision_proof=stable_digest(decision_payload),
    )
