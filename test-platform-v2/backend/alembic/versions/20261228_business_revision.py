"""Store scoped reviewed programs and candidate lineage."""

from alembic import op
import sqlalchemy as sa

revision = "20261228_business_revision"
down_revision = "20261228_v50_defect_scope"
branch_labels = None
depends_on = None

_TABLE = "qa_business_revision"


def upgrade():
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("pack_slug", sa.String(80), nullable=False),
        sa.Column("environment", sa.String(32), nullable=False),
        sa.Column("version_id", sa.String(36)),
        sa.Column("rule_key", sa.String(40), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("parent_id", sa.String(36)),
        sa.Column("active_key", sa.String(64), unique=True),
        sa.Column("proposal_key", sa.String(64), nullable=False, unique=True),
        sa.Column("definition", sa.JSON(), nullable=False),
        sa.Column("provenance", sa.JSON(), nullable=False),
        sa.Column("graph", sa.JSON(), nullable=False),
        sa.Column("author", sa.String(120), nullable=False),
        sa.Column("reviewer", sa.String(120)),
        sa.Column("review_note", sa.String(500), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("reviewed_at", sa.DateTime()),
    )
    op.create_index("ix_business_scope", _TABLE, ["project_id", "pack_slug", "environment", "version_id", "status"])


def downgrade():
    op.drop_table(_TABLE)
