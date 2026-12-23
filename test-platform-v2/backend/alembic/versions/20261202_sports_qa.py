"""Sports-only frozen suites and session links (additive; no legacy row updates)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261202_sports_qa"
down_revision = "20261122_v16_catalog_post_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite bootstrap may already create registered tables; pin schema here so
    # future model edits cannot silently change this historical migration.
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "sports_qa_suites" not in tables:
        op.create_table(
            "sports_qa_suites",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), nullable=False),
            sa.Column("environment_id", sa.Integer(), sa.ForeignKey("environment.id"), nullable=False),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("workflow_id", sa.String(36), sa.ForeignKey("workflow_definitions.id"), nullable=False),
            sa.Column("definition_json", sa.JSON(), nullable=False),
            sa.Column("checksum", sa.String(64), nullable=False),
            sa.Column("approved_by", sa.Integer(), sa.ForeignKey("sys_user.id")),
            sa.Column("approved_at", sa.DateTime(timezone=True)),
            sa.Column("expires_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_sports_qa_suites_project_id", "sports_qa_suites", ["project_id"])
    if "sports_qa_sessions" not in tables:
        op.create_table(
            "sports_qa_sessions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), nullable=False),
            sa.Column("suite_id", sa.String(36), sa.ForeignKey("sports_qa_suites.id"), nullable=False),
            sa.Column("version_task_id", sa.Integer(), sa.ForeignKey("version_task.id")),
            sa.Column("execution_run_id", sa.String(36), sa.ForeignKey("test_runs.id"), unique=True),
            sa.Column("requested_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=False),
            sa.Column("idempotency_key", sa.String(100), nullable=False),
            sa.Column("suite_checksum", sa.String(64), nullable=False),
            sa.Column("request_checksum", sa.String(64), nullable=False),
            sa.Column("manifest_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("project_id", "idempotency_key", name="uq_sports_qa_session_key"),
        )
        op.create_index("ix_sports_qa_sessions_project_id", "sports_qa_sessions", ["project_id"])


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    for table in ("sports_qa_sessions", "sports_qa_suites"):
        if table in tables:
            op.drop_table(table)
