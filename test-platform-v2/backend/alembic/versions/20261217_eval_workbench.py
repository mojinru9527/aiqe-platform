"""Add Senior QA Evaluator tables: eval_set, eval_item, eval_waiver, knowledge_patch."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261217_eval_workbench"
down_revision = "20261209_qa_agent_v2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    existing = set(insp.get_table_names())

    if "eval_set" not in existing:
        op.create_table(
            "eval_set",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("version_task_id", sa.Integer(), nullable=True),
            sa.Column("pack_slug", sa.String(80), nullable=False, server_default="demo-webapp"),
            sa.Column("target_version", sa.String(64), nullable=False, server_default=""),
            sa.Column("title", sa.String(240), nullable=False, server_default=""),
            sa.Column("scope_profile", sa.String(24), nullable=False, server_default="standard"),
            sa.Column("status", sa.String(32), nullable=False, server_default="in_review"),
            sa.Column("eval_set_hash", sa.String(80), nullable=False, server_default=""),
            sa.Column("source_refs_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("quality_score", sa.Float(), nullable=False, server_default="0"),
            sa.Column("quality_breakdown_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("ambiguities_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("exclusions_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("release_score", sa.Float(), nullable=True),
            sa.Column("release_verdict", sa.String(32), nullable=False, server_default="PENDING"),
            sa.Column("release_breakdown_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("created_by", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("approved_by", sa.Integer(), nullable=True),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        for col in ("project_id", "version_task_id", "pack_slug", "status", "release_verdict"):
            op.create_index(f"ix_eval_set_{col}", "eval_set", [col])

    if "eval_item" not in existing:
        op.create_table(
            "eval_item",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("eval_set_id", sa.Integer(), nullable=False),
            sa.Column("item_code", sa.String(32), nullable=False, server_default="EV-001"),
            sa.Column("dimension", sa.String(40), nullable=False, server_default="contract"),
            sa.Column("priority", sa.String(8), nullable=False, server_default="P1"),
            sa.Column("is_hard_gate", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("title", sa.String(240), nullable=False, server_default=""),
            sa.Column("source_trace_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("preconditions", sa.Text(), nullable=False, server_default=""),
            sa.Column("target_clients_json", sa.Text(), nullable=False, server_default='["desktop_chromium"]'),
            sa.Column("execution_mode", sa.String(32), nullable=False, server_default="react_agent"),
            sa.Column("executable_spec_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("oracle_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("review_action", sa.String(32), nullable=False, server_default="keep"),
            sa.Column("review_note", sa.Text(), nullable=False, server_default=""),
            sa.Column("latest_run_id", sa.String(64), nullable=True),
            sa.Column("execution_outcome", sa.String(24), nullable=False, server_default="NOT_RUN"),
            sa.Column("execution_summary_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        for col in ("eval_set_id", "dimension", "latest_run_id", "execution_outcome"):
            op.create_index(f"ix_eval_item_{col}", "eval_item", [col])

    if "eval_waiver" not in existing:
        op.create_table(
            "eval_waiver",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("eval_set_id", sa.Integer(), nullable=False),
            sa.Column("eval_item_id", sa.Integer(), nullable=False),
            sa.Column("waiver_type", sa.String(24), nullable=False, server_default="risk_waive"),
            sa.Column("priority_at_waive", sa.String(8), nullable=False, server_default="P1"),
            sa.Column("business_reason", sa.Text(), nullable=False, server_default=""),
            sa.Column("approver_name", sa.String(120), nullable=False, server_default=""),
            sa.Column("created_by", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("linked_defect_id", sa.Integer(), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
            sa.Column("status", sa.String(24), nullable=False, server_default="active"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        for col in ("project_id", "eval_set_id", "eval_item_id", "status"):
            op.create_index(f"ix_eval_waiver_{col}", "eval_waiver", [col])

    if "knowledge_patch" not in existing:
        op.create_table(
            "knowledge_patch",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("eval_set_id", sa.Integer(), nullable=True),
            sa.Column("target_version", sa.String(64), nullable=False, server_default=""),
            sa.Column("trigger_source", sa.String(40), nullable=False, server_default="req_kb_diff"),
            sa.Column("operation", sa.String(24), nullable=False, server_default="add"),
            sa.Column("target_source_id", sa.Integer(), nullable=True),
            sa.Column("card_type", sa.String(40), nullable=False, server_default="business_rule"),
            sa.Column("proposed_title", sa.String(200), nullable=False, server_default=""),
            sa.Column("proposed_content", sa.Text(), nullable=False, server_default=""),
            sa.Column("reason", sa.Text(), nullable=False, server_default=""),
            sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("applied_by", sa.Integer(), nullable=True),
            sa.Column("applied_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        for col in ("project_id", "eval_set_id", "target_source_id", "status"):
            op.create_index(f"ix_knowledge_patch_{col}", "knowledge_patch", [col])


def downgrade() -> None:
    for tbl in ("knowledge_patch", "eval_waiver", "eval_item", "eval_set"):
        op.drop_table(tbl)
