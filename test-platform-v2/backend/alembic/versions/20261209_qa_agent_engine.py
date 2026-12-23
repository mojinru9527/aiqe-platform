"""Add generic QA Agent engine tables (packs, runs, AI-compiled cases)."""
from alembic import op
import sqlalchemy as sa

revision = "20261209_qa_agent_engine"
down_revision = "20261207_sports_diagnoses"
branch_labels = None
depends_on = None


def upgrade():
    existing = set(sa.inspect(op.get_bind()).get_table_names())

    if "qa_agent_packs" not in existing:
        op.create_table(
            "qa_agent_packs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), nullable=False),
            sa.Column("slug", sa.String(80), nullable=False),
            sa.Column("display_name", sa.String(160), nullable=False),
            sa.Column("pack_dir", sa.String(300), nullable=False, server_default=""),
            sa.Column("risk_policy_json", sa.JSON(), nullable=False),
            sa.Column("config_override_json", sa.JSON(), nullable=False),
            sa.Column("custom_suites_json", sa.JSON(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("project_id", "slug", name="uq_qa_agent_pack_project_slug"),
        )
        op.create_index("ix_qa_agent_packs_project_id", "qa_agent_packs", ["project_id"])

    if "qa_agent_runs" not in existing:
        op.create_table(
            "qa_agent_runs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), nullable=False),
            sa.Column("pack_slug", sa.String(80), nullable=False),
            sa.Column("suite_id", sa.String(120), nullable=False),
            sa.Column("suite_name", sa.String(200), nullable=False, server_default=""),
            sa.Column("mode", sa.String(32), nullable=False, server_default="suite"),
            sa.Column("environment", sa.String(32), nullable=False, server_default="test"),
            sa.Column("risk_level", sa.String(8), nullable=False, server_default="L0"),
            sa.Column("approval_status", sa.String(32), nullable=False, server_default="AUTO_APPROVED"),
            sa.Column("approved_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=True),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.Column("status", sa.String(32), nullable=False, server_default="QUEUED"),
            sa.Column("outcome", sa.String(32), nullable=False, server_default="NOT_RUN"),
            sa.Column("total_cases", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("passed_cases", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("failed_cases", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("blocked_cases", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("summary_json", sa.JSON(), nullable=False),
            sa.Column("cases_json", sa.JSON(), nullable=False),
            sa.Column("artifacts_json", sa.JSON(), nullable=False),
            sa.Column("diagnosis_json", sa.JSON(), nullable=True),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        for col in ("project_id", "pack_slug", "suite_id"):
            op.create_index(f"ix_qa_agent_runs_{col}", "qa_agent_runs", [col])

    if "qa_agent_generated_cases" not in existing:
        op.create_table(
            "qa_agent_generated_cases",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), nullable=False),
            sa.Column("pack_slug", sa.String(80), nullable=False),
            sa.Column("source_type", sa.String(32), nullable=False, server_default="swagger_diff"),
            sa.Column("source_ref", sa.String(300), nullable=False, server_default=""),
            sa.Column("goal", sa.Text(), nullable=False, server_default=""),
            sa.Column("yaml_spec", sa.Text(), nullable=False, server_default=""),
            sa.Column("parsed_spec_json", sa.JSON(), nullable=False),
            sa.Column("model_meta_json", sa.JSON(), nullable=False),
            sa.Column("sandbox_run_id", sa.String(36), nullable=True),
            sa.Column("sandbox_status", sa.String(32), nullable=False, server_default="NOT_RUN"),
            sa.Column("sandbox_summary_json", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, server_default="DRAFT"),
            sa.Column("promoted_suite_id", sa.String(120), nullable=True),
            sa.Column("review_note", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=False),
            sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        for col in ("project_id", "pack_slug"):
            op.create_index(f"ix_qa_agent_generated_cases_{col}", "qa_agent_generated_cases", [col])


def downgrade():
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    for table in ("qa_agent_generated_cases", "qa_agent_runs", "qa_agent_packs"):
        if table in existing:
            op.drop_table(table)
