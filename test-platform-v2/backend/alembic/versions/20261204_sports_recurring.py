"""Sports-only recurring authorization, slots and project gate."""

import sqlalchemy as sa
from alembic import op

revision = "20261204_sports_recurring"
down_revision = "20261202_sports_qa"
branch_labels = None
depends_on = None


def upgrade():
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "sports_recurring" not in tables:
        op.create_table(
            "sports_recurring",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), nullable=False),
            sa.Column("suite_id", sa.String(36), sa.ForeignKey("sports_qa_suites.id"), nullable=False),
            sa.Column("schedule_id", sa.Integer(), sa.ForeignKey("test_schedule.id"), nullable=False, unique=True),
            sa.Column("version_task_id", sa.Integer(), sa.ForeignKey("version_task.id"), nullable=False),
            sa.Column("config", sa.JSON(), nullable=False),
            sa.Column("checksum", sa.String(64), nullable=False),
            sa.Column("snapshot", sa.JSON(), nullable=False),
            sa.Column("approved_by", sa.Integer(), sa.ForeignKey("sys_user.id"), nullable=True),
            sa.Column("approved_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("state", sa.String(30), nullable=False),
            sa.Column("next_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("reason", sa.String(500), nullable=False),
        )
        op.create_index("ix_sports_recurring_project_id", "sports_recurring", ["project_id"])
    if "sports_recurring_slots" not in tables:
        op.create_table(
            "sports_recurring_slots",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("template_id", sa.String(36), sa.ForeignKey("sports_recurring.id"), nullable=False),
            sa.Column("slot_key", sa.String(100), nullable=False),
            sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("session_id", sa.String(36), sa.ForeignKey("sports_qa_sessions.id"), nullable=True),
            sa.Column("status", sa.String(30), nullable=False),
            sa.Column("reason", sa.String(500), nullable=False),
            sa.UniqueConstraint("template_id", "slot_key", name="uq_sports_recurring_slot"),
        )
        op.create_index("ix_sports_recurring_slots_template_id", "sports_recurring_slots", ["template_id"])
    if "sports_project_gate" not in tables:
        op.create_table(
            "sports_project_gate",
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("sys_project.id"), primary_key=True),
            sa.Column("session_id", sa.String(36), nullable=True),
        )


def downgrade():
    for name in ["sports_project_gate", "sports_recurring_slots", "sports_recurring"]:
        op.drop_table(name)
