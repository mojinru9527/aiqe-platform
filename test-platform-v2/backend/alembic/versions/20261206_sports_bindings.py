"""Add immutable candidate mappings and session references without altering runs."""
from alembic import op
import sqlalchemy as sa

revision = "20261206_sports_bindings"
down_revision = "20261206_sports_candidates"
branch_labels = None
depends_on = None


def upgrade():
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "sports_qa_candidate_bindings" not in tables:
        op.create_table(
            "sports_qa_candidate_bindings",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), nullable=False),
            sa.Column("candidate_id", sa.String(36), sa.ForeignKey("sports_qa_candidates.id"), nullable=False),
            sa.Column("suite_id", sa.String(36), sa.ForeignKey("sports_qa_suites.id"), nullable=False),
            sa.Column("version_task_id", sa.Integer(), sa.ForeignKey("version_task.id"), nullable=False),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=False),
            sa.Column("idempotency_key", sa.String(100), nullable=False),
            sa.Column("request_checksum", sa.String(64), nullable=False),
            sa.Column("checksum", sa.String(64), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("project_id", "idempotency_key", name="uq_sports_binding_request"),
        )
        for column in ["project_id", "candidate_id"]:
            op.create_index(f"ix_sports_qa_candidate_bindings_{column}", "sports_qa_candidate_bindings", [column])
    if "sports_qa_candidate_runs" not in tables:
        op.create_table(
            "sports_qa_candidate_runs",
            sa.Column("session_id", sa.String(36), sa.ForeignKey("sports_qa_sessions.id"), primary_key=True),
            sa.Column("binding_id", sa.String(36), sa.ForeignKey("sports_qa_candidate_bindings.id"), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_sports_qa_candidate_runs_binding_id", "sports_qa_candidate_runs", ["binding_id"])


def downgrade():
    op.drop_table("sports_qa_candidate_runs")
    op.drop_table("sports_qa_candidate_bindings")
