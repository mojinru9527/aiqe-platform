"""Scope defect identity to the owning project and pack."""
from alembic import op
import sqlalchemy as sa

revision = "20261228_v50_defect_scope"
down_revision = "20261223_vnext17_kernel_closure"
branch_labels = None
depends_on = None

_TABLE = "qa_defect_ledger"
_SCOPE = ["project_id", "pack_slug", "fingerprint"]


def _change(old, new, name):
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(_TABLE):
        return
    constraints = inspector.get_unique_constraints(_TABLE)
    indexes = inspector.get_indexes(_TABLE)
    if any(c["column_names"] == new for c in constraints):
        return
    naming = {"uq": "uq_%(table_name)s_%(column_0_name)s"}
    with op.batch_alter_table(_TABLE, naming_convention=naming) as batch:
        for c in constraints:
            if c["column_names"] == old:
                batch.drop_constraint(c["name"] or "uq_qa_defect_ledger_fingerprint", type_="unique")
        for idx in indexes:
            if idx["unique"] and idx["column_names"] == old and not idx.get("duplicates_constraint"):
                batch.drop_index(idx["name"])
        batch.create_unique_constraint(name, new)


def upgrade():
    _change(["fingerprint"], _SCOPE, "uq_defect_scope")


def downgrade():
    # Never discard rows if a shared fingerprint prevents restoring global uniqueness.
    conn = op.get_bind()
    if sa.inspect(conn).has_table(_TABLE) and conn.execute(sa.text(
        "SELECT fingerprint FROM qa_defect_ledger GROUP BY fingerprint HAVING count(*) > 1"
    )).first():
        raise RuntimeError("Resolve duplicate fingerprints across projects before downgrade")
    _change(_SCOPE, ["fingerprint"], "uq_qa_defect_ledger_fingerprint")
