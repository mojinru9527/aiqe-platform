"""Senior QA Evaluator Models: EvalSet, EvalItem, EvalWaiver, and KnowledgePatch.

Implements the first-principles 7-dimension evaluation set, dual-layer scoring,
tiered scope profiles (lite/standard/full), Risk Waiver (WAIVED_FAIL / UPDATE_SPEC),
and cross-version Knowledge Base evolution (`vN -> v(N+1)`).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import TimestampMixin


class EvalSet(Base, TimestampMixin):
    """Versioned, reviewable, freezable evaluation set generated from requirements + KB."""

    __tablename__ = "eval_set"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(Integer, index=True)
    version_task_id: Mapped[int | None] = mapped_column(Integer, default=None, index=True)
    pack_slug: Mapped[str] = mapped_column(String(80), default="demo-webapp", index=True)
    target_version: Mapped[str] = mapped_column(String(64), default="")
    title: Mapped[str] = mapped_column(String(240), default="")
    # lite / standard / full
    scope_profile: Mapped[str] = mapped_column(String(24), default="standard")
    # draft / in_review / approved_frozen / running / completed
    status: Mapped[str] = mapped_column(String(32), default="in_review", index=True)
    eval_set_hash: Mapped[str] = mapped_column(String(80), default="")
    source_refs_json: Mapped[str] = mapped_column(Text, default="{}")
    # Layer 1: Eval-set own quality score (0-100)
    quality_score: Mapped[float] = mapped_column(Float, default=0.0)
    quality_breakdown_json: Mapped[str] = mapped_column(Text, default="{}")
    ambiguities_json: Mapped[str] = mapped_column(Text, default="[]")
    exclusions_json: Mapped[str] = mapped_column(Text, default="[]")
    # Layer 2: Post-execution release readiness score & 4-state verdict
    release_score: Mapped[float | None] = mapped_column(Float, default=None)
    # PENDING / GO / CONDITIONAL_GO / BLOCKED / NO_GO
    release_verdict: Mapped[str] = mapped_column(String(32), default="PENDING", index=True)
    release_breakdown_json: Mapped[str] = mapped_column(Text, default="{}")
    created_by: Mapped[int] = mapped_column(Integer, default=0)
    approved_by: Mapped[int | None] = mapped_column(Integer, default=None)
    approved_at: Mapped[datetime | None] = mapped_column(default=None)


class EvalItem(Base, TimestampMixin):
    """Single atomic, traceable, machine-verifiable evaluation item inside an EvalSet."""

    __tablename__ = "eval_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    eval_set_id: Mapped[int] = mapped_column(Integer, index=True)
    item_code: Mapped[str] = mapped_column(String(32), default="EV-001")
    # contract / state_machine / boundary_negative / compatibility_blast /
    # security_invariant / resilience_concurrency / client_ux
    dimension: Mapped[str] = mapped_column(String(40), default="contract", index=True)
    # P0 / P1 / P2
    priority: Mapped[str] = mapped_column(String(8), default="P1")
    is_hard_gate: Mapped[bool] = mapped_column(Boolean, default=False)
    title: Mapped[str] = mapped_column(String(240), default="")
    source_trace_json: Mapped[str] = mapped_column(Text, default="{}")
    preconditions: Mapped[str] = mapped_column(Text, default="")
    target_clients_json: Mapped[str] = mapped_column(Text, default='["desktop_chromium"]')
    # suite_step / react_agent / mobile_probe / manual_only
    execution_mode: Mapped[str] = mapped_column(String(32), default="react_agent")
    executable_spec_json: Mapped[str] = mapped_column(Text, default="{}")
    oracle_json: Mapped[str] = mapped_column(Text, default="{}")
    # keep / edited / deleted / added_by_human
    review_action: Mapped[str] = mapped_column(String(32), default="keep")
    review_note: Mapped[str] = mapped_column(Text, default="")
    latest_run_id: Mapped[str | None] = mapped_column(String(64), default=None, index=True)
    # NOT_RUN / PASS / FAIL / WAIVED_FAIL / BLOCKED
    execution_outcome: Mapped[str] = mapped_column(String(24), default="NOT_RUN", index=True)
    execution_summary_json: Mapped[str] = mapped_column(Text, default="{}")


class EvalWaiver(Base, TimestampMixin):
    """Time-bounded Risk Waiver (WAIVED_FAIL) or Spec Update (UPDATE_SPEC) record."""

    __tablename__ = "eval_waiver"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(Integer, index=True)
    eval_set_id: Mapped[int] = mapped_column(Integer, index=True)
    eval_item_id: Mapped[int] = mapped_column(Integer, index=True)
    # risk_waive / update_spec
    waiver_type: Mapped[str] = mapped_column(String(24), default="risk_waive")
    priority_at_waive: Mapped[str] = mapped_column(String(8), default="P1")
    business_reason: Mapped[str] = mapped_column(Text, default="")
    approver_name: Mapped[str] = mapped_column(String(120), default="")
    created_by: Mapped[int] = mapped_column(Integer, default=0)
    linked_defect_id: Mapped[int | None] = mapped_column(Integer, default=None)
    expires_at: Mapped[datetime | None] = mapped_column(default=None)
    # active / expired / resolved
    status: Mapped[str] = mapped_column(String(24), default="active", index=True)


class KnowledgePatch(Base, TimestampMixin):
    """Proposed cross-version Knowledge Base update (`add` / `update` / `supersede` / `deprecate`)."""

    __tablename__ = "knowledge_patch"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(Integer, index=True)
    eval_set_id: Mapped[int | None] = mapped_column(Integer, default=None, index=True)
    target_version: Mapped[str] = mapped_column(String(64), default="")
    # req_kb_diff / eval_review_feedback / execution_evidence / waiver_update_spec
    trigger_source: Mapped[str] = mapped_column(String(40), default="req_kb_diff")
    # add / update / supersede / deprecate
    operation: Mapped[str] = mapped_column(String(24), default="add")
    target_source_id: Mapped[int | None] = mapped_column(Integer, default=None, index=True)
    # domain_glossary / page_spec / user_journey / business_rule / defect_pattern
    card_type: Mapped[str] = mapped_column(String(40), default="business_rule")
    proposed_title: Mapped[str] = mapped_column(String(200), default="")
    proposed_content: Mapped[str] = mapped_column(Text, default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    # pending / applied / rejected
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    applied_by: Mapped[int | None] = mapped_column(Integer, default=None)
    applied_at: Mapped[datetime | None] = mapped_column(default=None)
