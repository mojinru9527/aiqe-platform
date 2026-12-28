"""VNext.15 Senior QA Governance & Persistence Models (6 core tables, 100% project-agnostic)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _uuid() -> str:
    return str(uuid.uuid4())


class QaReleaseVersion(Base):
    """Release version governance ledger with 3-state signoff (GO / CONDITIONAL_GO / NO_GO)."""

    __tablename__ = "qa_release_versions"
    __table_args__ = (
        UniqueConstraint("project_id", "pack_slug", "version_code", name="uq_qa_release_version_code"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    version_code: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    pack_slug: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="TESTING", index=True, nullable=False)
    signed_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sign_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    waiver_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    fed_back_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class QaOrchestrationSessionRecord(Base):
    """Durable store for NL Orchestration sessions linked to release versions."""

    __tablename__ = "qa_orchestration_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    version_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    session_id: Mapped[str] = mapped_column(String(80), unique=True, index=True, nullable=False)
    pack_slug: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    environment: Mapped[str] = mapped_column(String(32), default="test", nullable=False)
    mode: Mapped[str] = mapped_column(String(32), default="orchestrate", nullable=False)
    state: Mapped[str] = mapped_column(String(32), default="UNDERSTAND", index=True, nullable=False)
    plan_digest: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    session_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class QaRunTrace(Base):
    """Step-by-step whitebox execution trace (thought -> action -> observation -> screenshot)."""

    __tablename__ = "qa_run_traces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    session_id: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    step_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    step_id: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="PASS", nullable=False)
    thought: Mapped[str] = mapped_column(Text, default="", nullable=False)
    action_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    observation_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    assertions_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    screenshot_path: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class QaDefectLedger(Base):
    """Cross-version SHA256-fingerprinted defect ledger for automatic regression re-verification."""

    __tablename__ = "qa_defect_ledger"
    __table_args__ = (
        UniqueConstraint("project_id", "pack_slug", "fingerprint", name="uq_defect_scope"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    pack_slug: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    first_version_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    last_version_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    severity: Mapped[str] = mapped_column(String(8), default="P1", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="OPEN", index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    root_cause: Mapped[str] = mapped_column(Text, default="", nullable=False)
    fix_suggestion: Mapped[str] = mapped_column(Text, default="", nullable=False)
    repro_pack_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)

    @property
    def business_finding(self) -> bool:
        return all((self.repro_pack_json or {}).get(k) for k in (
            "revision", "rule_key", "check_id", "subject", "evidence_digest", "run_id"
        ))


class QaHealPatchReview(Base):
    """Persistent audit ledger for runtime self-heal selector patch reviews."""

    __tablename__ = "qa_heal_patch_reviews"
    __table_args__ = (
        UniqueConstraint("project_id", "proposal_id", name="uq_qa_heal_patch_project_proposal"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    proposal_id: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    pack_slug: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    session_id: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="PENDING_REVIEW", index=True, nullable=False)
    reviewer: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class QaKnowledgeFeedbackLog(Base):
    """Knowledge flywheel log recording rules, automations, and healed elements fed back from runs."""

    __tablename__ = "qa_knowledge_feedback_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    version_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    session_id: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    item_type: Mapped[str] = mapped_column(String(32), default="rule", index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    applied_by: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    applied_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class QaEvalRevision(Base):
    """Durable store for versioned evaluation suites (Rev 1 -> Rev 2) & inline user edits."""

    __tablename__ = "qa_eval_revisions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    pack_slug: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    version_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    version_code: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    title: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    revision_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)
