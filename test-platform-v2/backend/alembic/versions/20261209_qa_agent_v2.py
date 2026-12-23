"""Add progress_json on qa_agent_runs + Account Pool leases + declarative schedules."""
from alembic import op
import sqlalchemy as sa

revision = "20261209_qa_agent_v2"
down_revision = "20261209_qa_agent_engine"
branch_labels = None
depends_on = None


def upgrade():
    insp = sa.inspect(op.get_bind())
    existing = set(insp.get_table_names())

    if "qa_agent_runs" in existing:
        cols = {c["name"] for c in insp.get_columns("qa_agent_runs")}
        if "progress_json" not in cols:
            op.add_column("qa_agent_runs", sa.Column("progress_json", sa.JSON(), nullable=True))

    if "qa_agent_account_leases" not in existing:
        op.create_table(
            "qa_agent_account_leases",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), nullable=False),
            sa.Column("pack_slug", sa.String(80), nullable=False),
            sa.Column("role", sa.String(40), nullable=False, server_default="user"),
            sa.Column("account_label", sa.String(120), nullable=False),
            sa.Column("secret_ref", sa.String(160), nullable=False, server_default=""),
            sa.Column("status", sa.String(24), nullable=False, server_default="FREE"),
            sa.Column("holder_run_id", sa.String(36), nullable=True),
            sa.Column("fencing_token", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("leased_until", sa.DateTime(), nullable=True),
            sa.Column("last_logout_verified", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("quarantine_reason", sa.Text(), nullable=False, server_default=""),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("project_id", "pack_slug", "account_label", name="uq_qa_agent_account_slot"),
        )
        for col in ("project_id", "pack_slug"):
            op.create_index(f"ix_qa_agent_account_leases_{col}", "qa_agent_account_leases", [col])

    if "qa_agent_schedules" not in existing:
        op.create_table(
            "qa_agent_schedules",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), nullable=False),
            sa.Column("pack_slug", sa.String(80), nullable=False),
            sa.Column("suite_id", sa.String(120), nullable=False),
            sa.Column("name", sa.String(200), nullable=False),
            sa.Column("environment", sa.String(32), nullable=False, server_default="test"),
            sa.Column("interval_minutes", sa.Integer(), nullable=False, server_default="60"),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("risk_level", sa.String(8), nullable=False, server_default="L0"),
            sa.Column("approved_template_hash", sa.String(64), nullable=False, server_default=""),
            sa.Column("approved_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=True),
            sa.Column("max_runs", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("total_runs", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_run_id", sa.String(36), nullable=True),
            sa.Column("last_run_at", sa.DateTime(), nullable=True),
            sa.Column("next_run_at", sa.DateTime(), nullable=True),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        for col in ("project_id", "pack_slug"):
            op.create_index(f"ix_qa_agent_schedules_{col}", "qa_agent_schedules", [col])


def downgrade():
    insp = sa.inspect(op.get_bind())
    existing = set(insp.get_table_names())
    for table in ("qa_agent_schedules", "qa_agent_account_leases"):
        if table in existing:
            op.drop_table(table)
    if "qa_agent_runs" in existing:
        cols = {c["name"] for c in insp.get_columns("qa_agent_runs")}
        if "progress_json" in cols:
            op.drop_column("qa_agent_runs", "progress_json")
