"""Generic project-agnostic QA Agent models (Packs, Runs, AI-Compiled Cases)."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _uuid() -> str:
    return str(uuid.uuid4())


class QaAgentPack(Base):
    """Project-level reusable QA Agent Pack binding & config overrides."""

    __tablename__ = "qa_agent_packs"
    __table_args__ = (UniqueConstraint("project_id", "slug", name="uq_qa_agent_pack_project_slug"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, ForeignKey("sys_project.id"), index=True, nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    pack_dir: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    risk_policy_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    config_override_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    custom_suites_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)



class QaAgentRun(Base):
    """One execution of a declarative suite, batch patrol, AI exploration, or sandbox trial."""

    __tablename__ = "qa_agent_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, ForeignKey("sys_project.id"), index=True, nullable=False)
    pack_slug: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    suite_id: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    suite_name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    mode: Mapped[str] = mapped_column(String(32), default="suite", nullable=False)
    environment: Mapped[str] = mapped_column(String(32), default="test", nullable=False)
    risk_level: Mapped[str] = mapped_column(String(8), default="L0", nullable=False)
    approval_status: Mapped[str] = mapped_column(String(32), default="AUTO_APPROVED", nullable=False)
    approved_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("sys_user.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="QUEUED", nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), default="NOT_RUN", nullable=False)
    total_cases: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    passed_cases: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_cases: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    blocked_cases: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    summary_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    cases_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    artifacts_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    progress_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    diagnosis_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[int] = mapped_column(Integer, ForeignKey("sys_user.id"), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class QaAgentGeneratedCase(Base):
    """AI-compiled executable YAML/JSON test scenario awaiting sandbox trial & promotion."""

    __tablename__ = "qa_agent_generated_cases"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, ForeignKey("sys_project.id"), index=True, nullable=False)
    pack_slug: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), default="swagger_diff", nullable=False)
    source_ref: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    goal: Mapped[str] = mapped_column(Text, default="", nullable=False)
    yaml_spec: Mapped[str] = mapped_column(Text, default="", nullable=False)
    parsed_spec_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    model_meta_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    sandbox_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    sandbox_status: Mapped[str] = mapped_column(String(32), default="NOT_RUN", nullable=False)
    sandbox_summary_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="DRAFT", nullable=False)
    promoted_suite_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    review_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_by: Mapped[int] = mapped_column(Integer, ForeignKey("sys_user.id"), nullable=False)
    reviewed_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("sys_user.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class QaAgentAccountLease(Base):
    """Generic project-agnostic Account Pool with TTL, fencing token, and quarantine."""

    __tablename__ = "qa_agent_account_leases"
    __table_args__ = (UniqueConstraint("project_id", "pack_slug", "account_label", name="uq_qa_agent_account_slot"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, ForeignKey("sys_project.id"), index=True, nullable=False)
    pack_slug: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    role: Mapped[str] = mapped_column(String(40), default="user", nullable=False)
    account_label: Mapped[str] = mapped_column(String(120), nullable=False)
    secret_ref: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="FREE", nullable=False)  # FREE / LEASED / QUARANTINED
    holder_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    fencing_token: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    leased_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_logout_verified: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    quarantine_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class QaAgentSchedule(Base):
    """Native declarative schedule binding any Project Pack suite to recurring runs."""

    __tablename__ = "qa_agent_schedules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[int] = mapped_column(Integer, ForeignKey("sys_project.id"), index=True, nullable=False)
    pack_slug: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    suite_id: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    environment: Mapped[str] = mapped_column(String(32), default="test", nullable=False)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    risk_level: Mapped[str] = mapped_column(String(8), default="L0", nullable=False)
    approved_template_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    approved_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("sys_user.id"), nullable=True)
    max_runs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # 0 = unlimited
    total_runs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[int] = mapped_column(Integer, ForeignKey("sys_user.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


