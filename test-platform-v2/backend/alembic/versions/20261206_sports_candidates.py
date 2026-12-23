"""Persist sports text proposals and immutable content reviews."""
from alembic import op
import sqlalchemy as sa

revision = "20261206_sports_candidates"
down_revision = "20261204_sports_recurring"
branch_labels = None
depends_on = None


def upgrade():
    if "sports_qa_candidates" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "sports_qa_candidates",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), nullable=False),
        sa.Column("version_task_id", sa.Integer(), sa.ForeignKey("version_task.id"), nullable=True),
        sa.Column("requested_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("idempotency_key", sa.String(100), nullable=False),
        sa.Column("request_checksum", sa.String(64), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("review", sa.JSON(), nullable=True),
        sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("project_id", "idempotency_key", name="uq_sports_candidate_request"),
    )
    op.create_index("ix_sports_qa_candidates_project_id", "sports_qa_candidates", ["project_id"])


def downgrade():
    op.drop_table("sports_qa_candidates")
