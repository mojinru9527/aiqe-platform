"""VNext.17: Add environment.prod_write_mode and qa_eval_revisions persistence table."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261223_vnext17_kernel_closure"
down_revision = "20261223_vnext15_qa_governance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    existing_tables = set(insp.get_table_names())

    if "environment" in existing_tables:
        env_cols = {c["name"] for c in insp.get_columns("environment")}
        if "prod_write_mode" not in env_cols:
            op.add_column(
                "environment",
                sa.Column(
                    "prod_write_mode",
                    sa.String(32),
                    nullable=False,
                    server_default="STRICT_READONLY",
                ),
            )

    if "qa_eval_revisions" not in existing_tables:
        op.create_table(
            "qa_eval_revisions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("pack_slug", sa.String(80), nullable=False),
            sa.Column("version_id", sa.String(36), nullable=True),
            sa.Column("version_code", sa.String(64), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("title", sa.String(240), nullable=False, server_default=""),
            sa.Column("revision_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        for col in ("project_id", "pack_slug", "version_id", "version_code"):
            op.create_index(f"ix_qa_eval_revisions_{col}", "qa_eval_revisions", [col])


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    existing_tables = set(insp.get_table_names())

    if "qa_eval_revisions" in existing_tables:
        op.drop_table("qa_eval_revisions")

    if "environment" in existing_tables:
        env_cols = {c["name"] for c in insp.get_columns("environment")}
        if "prod_write_mode" in env_cols:
            with op.batch_alter_table("environment") as batch_op:
                batch_op.drop_column("prod_write_mode")
