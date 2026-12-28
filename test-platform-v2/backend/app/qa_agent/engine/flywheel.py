"""Closed-Loop Knowledge Flywheel Engine (M4).

Bridges verified run findings, approved self-heal selector patches, and Pack baseline rules
back into LLM eval design, grey-box root-cause diagnosis, and ReAct live investigation.
100% generic platform core — never mutates tracked public packs on disk.
"""

from __future__ import annotations

import logging

from collections.abc import Sequence
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.models.qa_governance import QaHealPatchReview, QaKnowledgeFeedbackLog
from app.qa_agent import governance_store
from app.qa_agent.engine.knowledge_scope import KnowledgeScope
from app.qa_agent.pack_loader import load_pack_business_rules
from app.qa_agent.schema import ProjectPackConfig


def _norm_title(text: str) -> str:
    return " ".join((text or "").strip().lower().split())


def load_effective_knowledge_rules(
    db: Session | None,
    *,
    project_id: int,
    pack_slug: str,
    pack: ProjectPackConfig | None = None,
    max_rules: int | None = 40,
    version_id: str | None = None,
    environment: str = "test",
    include_superseded_references: bool = False,
) -> list[dict[str, Any]]:
    """Return deduplicated knowledge rules ordered: flywheel feedback -> approved heals -> pack baseline."""
    slug = (pack_slug or (pack.slug if pack is not None else "")).strip()
    scope = KnowledgeScope(project_id, slug, version_id, environment)
    ordered: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    revoked: set[str] = set()

    def _append(rule: dict[str, Any]) -> None:
        title = str(rule.get("title") or "").strip()
        if not title:
            return
        key = _norm_title(title)
        if key in revoked or (key in seen_titles and not include_superseded_references):
            return
        seen_titles.add(key)
        ordered.append(rule)

    if db is not None:
        try:
            stmt = (
                select(QaKnowledgeFeedbackLog)
                .where(
                    QaKnowledgeFeedbackLog.project_id == int(project_id),
                    QaKnowledgeFeedbackLog.item_type == "rule",
                    QaKnowledgeFeedbackLog.payload_json["pack_slug"].as_string() == slug,
                    or_(QaKnowledgeFeedbackLog.version_id.is_(None), QaKnowledgeFeedbackLog.version_id == version_id),
                )
                .order_by(QaKnowledgeFeedbackLog.version_id.is_(None), QaKnowledgeFeedbackLog.applied_at.desc(),
                          QaKnowledgeFeedbackLog.id.desc())
            )
            for row in db.execute(stmt).scalars().all():
                payload = row.payload_json if isinstance(row.payload_json, dict) else {}
                if payload.get("review_status") == "revoked":
                    if scope.allows({**payload, "review_status": "approved"}):
                        revoked.add(_norm_title(row.title))
                    continue
                if not scope.allows(payload) or payload.get("source") == "sub_goal_result":
                    continue
                detail = str(
                    payload.get("detail")
                    or payload.get("rule")
                    or payload.get("fix_suggestion")
                    or payload.get("reason")
                    or row.title
                ).strip()
                raw_src = str(payload.get("source") or "")
                rule_src = raw_src if raw_src in ("manual_rule", "onboarding_review") else "feedback_flywheel"
                _append(
                    {
                        "id": str(row.id),
                        "title": row.title,
                        "detail": detail,
                        "version_id": row.version_id,
                        "redline": bool(payload.get("redline")),
                        "aliases": payload.get("aliases") or [],
                        "authority": "lead" if rule_src == "feedback_flywheel" else "reference",
                        "source": rule_src,
                        "applied_by": str(row.applied_by or ""),
                    }
                )
        except Exception as exc:
            logging.getLogger(__name__).debug("Optional feedback unavailable: %s", type(exc).__name__)

        try:
            heal_stmt = (
                select(QaHealPatchReview)
                .where(
                    QaHealPatchReview.project_id == int(project_id),
                    QaHealPatchReview.status == "APPROVED",
                )
                .order_by(QaHealPatchReview.updated_at.desc())
            )
            if slug:
                heal_stmt = heal_stmt.where(QaHealPatchReview.pack_slug == slug)
            for hrow in db.execute(heal_stmt).scalars().all():
                hp = hrow.payload_json if isinstance(hrow.payload_json, dict) else {}
                if not scope.allows(hp, bound=True):
                    continue
                page_ref = str(hp.get("page_ref") or "").strip()
                control_ref = str(hp.get("control_ref") or "").strip()
                new_sel = str(hp.get("new_selector") or hp.get("after_selector") or "").strip()
                if not new_sel:
                    continue
                target = ".".join(part for part in (page_ref, control_ref) if part) or hrow.proposal_id
                _append(
                    {
                        "id": str(hrow.proposal_id),
                        "title": f"已批准定位自愈：{target}",
                        "detail": f"优先使用已验证的新选择器 {new_sel}",
                        "source": "approved_heal",
                        "applied_by": str(hrow.reviewer or ""),
                    }
                )
        except Exception as exc:
            logging.getLogger(__name__).debug("Optional feedback unavailable: %s", type(exc).__name__)

    baseline_rules: list[dict[str, Any]] = []
    if pack is not None:
        sources = getattr(pack, "sources", None)
        if sources is not None and isinstance(getattr(sources, "business_rules", None), list):
            baseline_rules = [r for r in sources.business_rules if isinstance(r, dict)]
    if not baseline_rules and slug and pack is None:
        try:
            baseline_rules = load_pack_business_rules(slug)
        except Exception:
            baseline_rules = []

    for idx, br in enumerate(baseline_rules, start=1):
        if not scope.allows(br, bound=True):
            continue
        title = str(br.get("title") or br.get("name") or br.get("id") or f"Rule-{idx}").strip()
        detail = str(br.get("detail") or br.get("description") or br.get("rule") or title).strip()
        _append(
            {
                "id": str(br.get("id") or f"pack-rule-{idx}"),
                "title": title[:240],
                "detail": detail,
                "aliases": br.get("aliases") or [],
                "source_digest": br.get("source_digest"),
                "authority": "reference",
                "source": "pack_baseline",
                "applied_by": "pack",
            }
        )

    return ordered if max_rules is None else ordered[: max(1, int(max_rules))]


def load_approved_selector_overrides(
    db: Session | None,
    *,
    project_id: int,
    pack_slug: str,
    version_id: str | None = None,
    environment: str = "test",
) -> dict[str, str]:
    """Return mapping `{"<page_ref>.<control_ref>": "<new_selector>"}` from approved heal reviews."""
    if db is None:
        return {}
    slug = (pack_slug or "").strip()
    overrides: dict[str, str] = {}
    scope = KnowledgeScope(project_id, slug, version_id, environment)
    try:
        stmt = (
            select(QaHealPatchReview)
            .where(
                QaHealPatchReview.project_id == int(project_id),
                QaHealPatchReview.status == "APPROVED",
            )
            .order_by(QaHealPatchReview.updated_at.desc())
        )
        if slug:
            stmt = stmt.where(QaHealPatchReview.pack_slug == slug)
        for row in db.execute(stmt).scalars().all():
            payload = row.payload_json if isinstance(row.payload_json, dict) else {}
            if not scope.allows(payload, bound=True):
                continue
            new_sel = str(payload.get("new_selector") or payload.get("after_selector") or "").strip()
            if not new_sel:
                continue
            page_ref = str(payload.get("page_ref") or "").strip()
            control_ref = str(payload.get("control_ref") or "").strip()
            key = f"{page_ref}.{control_ref}".strip(".") if (page_ref or control_ref) else str(row.proposal_id)
            if key and key not in overrides:
                overrides[key] = new_sel
    except Exception:
        return {}
    return overrides


def derive_run_feedback_candidates(
    session_json: dict[str, Any] | None,
    *,
    pack_slug: str,
) -> list[dict[str, Any]]:
    """Extract structured rule feedback candidates from a run's `report.findings` and `sub_goal_results`."""
    data = session_json if isinstance(session_json, dict) else {}
    report = data["report"] if isinstance(data.get("report"), dict) else {}
    candidates: list[dict[str, Any]] = []
    seen_titles: set[str] = set()

    def _add(title: str, payload: dict[str, Any]) -> None:
        clean_title = title.strip()[:240]
        if not clean_title:
            return
        key = _norm_title(clean_title)
        if key in seen_titles:
            return
        seen_titles.add(key)
        candidates.append(
            {
                "item_type": "rule",
                "title": clean_title,
                "payload": {**payload, "pack_slug": pack_slug},
            }
        )

    for finding in report.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        f_title = str(finding.get("title") or finding.get("sub_goal_id") or "").strip()
        root_cause = str(finding.get("root_cause") or finding.get("reason") or "").strip()
        fix = str(finding.get("fix_suggestion") or "").strip()
        rule_title = f"回归防线：{f_title}" if f_title else root_cause[:120]
        _add(
            rule_title,
            {
                "source": "run_finding",
                "detail": root_cause or fix or f_title,
                "root_cause": root_cause[:400],
                "fix_suggestion": fix[:400],
                "severity": str(finding.get("severity") or "P1"),
                "fingerprint": str(finding.get("fingerprint") or ""),
            },
        )

    if not candidates:
        for sr in report.get("sub_goal_results") or []:
            if not isinstance(sr, dict):
                continue
            outcome = str(sr.get("outcome") or "").upper()
            # Runtime feedback is an observation, never an oracle learned from a 200.
            summary = ((sr.get("evidence") or {}).get("summary") or {})
            if outcome not in ("PASS", "FAIL") or not summary.get("verified_checks"):
                continue
            st_title = str(sr.get("title") or sr.get("sub_goal_id") or "").strip()
            reason = str(sr.get("reason") or f"实测结论：{outcome}").strip()
            prefix = "待复核反例" if outcome == "FAIL" else "待复核运行观察"
            _add(
                f"{prefix}：{st_title}" if st_title else reason[:120],
                {
                    "source": "sub_goal_result",
                    "review_status": "pending",
                    "outcome": outcome,
                    "detail": reason[:400],
                    "target_ref": str(sr.get("target_ref") or ""),
                },
            )

    return candidates[:20]


def record_run_flywheel_feedback(
    db: Session,
    *,
    project_id: int,
    run_id: str,
    pack_slug: str,
    applied_by: str,
    items: Sequence[dict[str, Any]] | None = None,
    version_id: str | None = None,
    session_json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist explicit or derived run feedback into `QaKnowledgeFeedbackLog` and commit."""
    resolved_items: list[dict[str, Any]] = []
    if items:
        for raw in items:
            if not isinstance(raw, dict):
                continue
            payload = dict(raw.get("payload") or {}) if isinstance(raw.get("payload"), dict) else {}
            payload.setdefault("pack_slug", pack_slug)
            payload["source"] = "runtime_feedback"
            payload["review_status"] = "pending"
            resolved_items.append(
                {
                    "item_type": str(raw.get("item_type") or "rule"),
                    "title": str(raw.get("title") or "").strip(),
                    "payload": payload,
                }
            )
    else:
        resolved_items = derive_run_feedback_candidates(session_json, pack_slug=pack_slug)

    if not resolved_items:
        raise APIException(
            code=400,
            msg="NO_FEEDBACK_CANDIDATES: 当前任务暂无可沉淀的规则或结论，请手动传入 items",
            http_status=400,
        )

    res = governance_store.record_knowledge_feedback(
        db,
        project_id=project_id,
        session_id=run_id,
        items=resolved_items,
        applied_by=applied_by,
        version_id=version_id,
    )
    db.commit()
    return {**res, "pack_slug": pack_slug}
