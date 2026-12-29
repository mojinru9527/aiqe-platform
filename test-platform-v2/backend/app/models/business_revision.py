"""Append-only business definitions with one active revision per scoped rule."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.core.db import Base


class QaBusinessRevision(Base):
    __tablename__ = "qa_business_revision"
    __table_args__ = (Index("ix_business_scope", "project_id", "pack_slug", "environment", "version_id", "status"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[int] = mapped_column(Integer)
    pack_slug: Mapped[str] = mapped_column(String(80))
    environment: Mapped[str] = mapped_column(String(32))
    version_id: Mapped[str | None] = mapped_column(String(36))
    rule_key: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(24), default="pending")
    parent_id: Mapped[str | None] = mapped_column(String(36))
    # NULL for all historical/pending rows. Uniqueness also covers simultaneous reviews.
    active_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    proposal_key: Mapped[str] = mapped_column(String(64), unique=True)
    definition: Mapped[dict] = mapped_column(JSON)
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    graph: Mapped[dict] = mapped_column(JSON, default=dict)
    author: Mapped[str] = mapped_column(String(120))
    reviewer: Mapped[str | None] = mapped_column(String(120))
    review_note: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)


class QaContractLibrary(Base):
    """One replaceable, versioned learning snapshot per test scope."""

    __tablename__ = "qa_contract_library"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[int] = mapped_column(Integer)
    pack_slug: Mapped[str] = mapped_column(String(80))
    version_id: Mapped[str | None] = mapped_column(String(36))
    environment: Mapped[str] = mapped_column(String(32))
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    primary_service: Mapped[str] = mapped_column(String(160))
    documents: Mapped[list] = mapped_column(JSON, deferred=True)
    links: Mapped[list] = mapped_column(JSON, default=list)

    @declared_attr.directive
    def __mapper_args__(cls) -> dict:
        return {"version_id_col": cls.generation}
