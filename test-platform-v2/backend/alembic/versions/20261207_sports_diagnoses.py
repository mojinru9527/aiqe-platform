"""Persist immutable sports A4 drafts, without touching execution facts."""
from alembic import op
import sqlalchemy as sa

revision = "20261207_sports_diagnoses"
down_revision = "20261206_sports_bindings"
branch_labels = None
depends_on = None


def upgrade():
    if "sports_qa_diagnoses" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "sports_qa_diagnoses",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), nullable=False),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("sports_qa_sessions.id"), nullable=False),
        sa.Column("requested_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("idempotency_key", sa.String(100), nullable=False),
        sa.Column("request_checksum", sa.String(64), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("project_id", "session_id", "idempotency_key", name="uq_sports_diagnosis_request"),
    )
    for column in ["project_id", "session_id"]:
        op.create_index(f"ix_sports_qa_diagnoses_{column}", "sports_qa_diagnoses", [column])


def downgrade():
    op.drop_table("sports_qa_diagnoses")
