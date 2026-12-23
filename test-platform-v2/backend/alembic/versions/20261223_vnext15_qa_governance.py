"""VNext.15: Add 6 Senior QA governance & persistence tables."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261223_vnext15_qa_governance"
down_revision = "20261217_eval_workbench"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    existing = set(insp.get_table_names())

    if "qa_release_versions" not in existing:
        op.create_table(
            "qa_release_versions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("version_code", sa.String(64), nullable=False),
            sa.Column("title", sa.String(240), nullable=False, server_default=""),
            sa.Column("pack_slug", sa.String(80), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, server_default="TESTING"),
            sa.Column("signed_by", sa.String(120), nullable=True),
            sa.Column("signed_at", sa.DateTime(), nullable=True),
            sa.Column("sign_note", sa.Text(), nullable=False, server_default=""),
            sa.Column("waiver_json", sa.JSON(), nullable=False),
            sa.Column("fed_back_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("project_id", "pack_slug", "version_code", name="uq_qa_release_version_code"),
        )
        for col in ("project_id", "version_code", "pack_slug", "status"):
            op.create_index(f"ix_qa_release_versions_{col}", "qa_release_versions", [col])

    if "qa_orchestration_sessions" not in existing:
        op.create_table(
            "qa_orchestration_sessions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("version_id", sa.String(36), nullable=True),
            sa.Column("session_id", sa.String(80), nullable=False, unique=True),
            sa.Column("pack_slug", sa.String(80), nullable=False),
            sa.Column("environment", sa.String(32), nullable=False, server_default="test"),
            sa.Column("mode", sa.String(32), nullable=False, server_default="orchestrate"),
            sa.Column("state", sa.String(32), nullable=False, server_default="UNDERSTAND"),
            sa.Column("plan_digest", sa.String(64), nullable=False, server_default=""),
            sa.Column("session_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        for col in ("project_id", "version_id", "pack_slug", "state"):
            op.create_index(f"ix_qa_orchestration_sessions_{col}", "qa_orchestration_sessions", [col])

    if "qa_run_traces" not in existing:
        op.create_table(
            "qa_run_traces",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("session_id", sa.String(80), nullable=False),
            sa.Column("step_index", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("step_id", sa.String(80), nullable=False, server_default=""),
            sa.Column("status", sa.String(24), nullable=False, server_default="PASS"),
            sa.Column("thought", sa.Text(), nullable=False, server_default=""),
            sa.Column("action_json", sa.JSON(), nullable=False),
            sa.Column("observation_json", sa.JSON(), nullable=False),
            sa.Column("assertions_json", sa.JSON(), nullable=False),
            sa.Column("screenshot_path", sa.String(500), nullable=False, server_default=""),
            sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        for col in ("project_id", "session_id"):
            op.create_index(f"ix_qa_run_traces_{col}", "qa_run_traces", [col])

    if "qa_defect_ledger" not in existing:
        op.create_table(
            "qa_defect_ledger",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("pack_slug", sa.String(80), nullable=False),
            sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
            sa.Column("first_version_id", sa.String(36), nullable=True),
            sa.Column("last_version_id", sa.String(36), nullable=True),
            sa.Column("severity", sa.String(8), nullable=False, server_default="P1"),
            sa.Column("status", sa.String(32), nullable=False, server_default="OPEN"),
            sa.Column("title", sa.String(300), nullable=False, server_default=""),
            sa.Column("root_cause", sa.Text(), nullable=False, server_default=""),
            sa.Column("fix_suggestion", sa.Text(), nullable=False, server_default=""),
            sa.Column("repro_pack_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        for col in ("project_id", "pack_slug", "first_version_id", "last_version_id", "status"):
            op.create_index(f"ix_qa_defect_ledger_{col}", "qa_defect_ledger", [col])

    if "qa_heal_patch_reviews" not in existing:
        op.create_table(
            "qa_heal_patch_reviews",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("proposal_id", sa.String(80), nullable=False),
            sa.Column("pack_slug", sa.String(80), nullable=False),
            sa.Column("session_id", sa.String(80), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, server_default="PENDING_REVIEW"),
            sa.Column("reviewer", sa.String(120), nullable=False, server_default=""),
            sa.Column("payload_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("project_id", "proposal_id", name="uq_qa_heal_patch_project_proposal"),
        )
        for col in ("project_id", "proposal_id", "pack_slug", "session_id", "status"):
            op.create_index(f"ix_qa_heal_patch_reviews_{col}", "qa_heal_patch_reviews", [col])

    if "qa_knowledge_feedback_logs" not in existing:
        op.create_table(
            "qa_knowledge_feedback_logs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("version_id", sa.String(36), nullable=True),
            sa.Column("session_id", sa.String(80), nullable=False),
            sa.Column("item_type", sa.String(32), nullable=False, server_default="rule"),
            sa.Column("title", sa.String(240), nullable=False, server_default=""),
            sa.Column("payload_json", sa.JSON(), nullable=False),
            sa.Column("applied_by", sa.String(120), nullable=False, server_default=""),
            sa.Column("applied_at", sa.DateTime(), nullable=False),
        )
        for col in ("project_id", "version_id", "session_id", "item_type"):
            op.create_index(f"ix_qa_knowledge_feedback_logs_{col}", "qa_knowledge_feedback_logs", [col])


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    existing = set(insp.get_table_names())
    for tbl in (
        "qa_knowledge_feedback_logs",
        "qa_heal_patch_reviews",
        "qa_defect_ledger",
        "qa_run_traces",
        "qa_orchestration_sessions",
        "qa_release_versions",
    ):
        if tbl in existing:
            op.drop_table(tbl)
