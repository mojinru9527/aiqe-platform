"""Isolate learned contract metadata and sampled relationships per project version."""

from alembic import op
import sqlalchemy as sa

revision = "20261229_contract_library"
down_revision = "20261228_business_revision"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("qa_contract_library"):
        op.create_table(
            "qa_contract_library",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("pack_slug", sa.String(80), nullable=False),
            sa.Column("version_id", sa.String(36)),
            sa.Column("environment", sa.String(32), nullable=False),
            sa.Column("generation", sa.Integer(), nullable=False),
            sa.Column("primary_service", sa.String(160), nullable=False),
            sa.Column("documents", sa.JSON(), nullable=False),
            sa.Column("links", sa.JSON(), nullable=False),
        )


def downgrade():
    op.drop_table("qa_contract_library")
