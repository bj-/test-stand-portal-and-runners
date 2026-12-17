"""Immutable test inventory per repository snapshot."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0028"
down_revision = "0027"
branch_labels = depends_on = None


def upgrade():
    op.create_table("case_catalog",
        sa.Column("snapshot", sa.String(64), primary_key=True),
        sa.Column("identity", sa.String(160), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("search", sa.Text(), nullable=False),
        sa.Column("payload", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False))


def downgrade():
    op.drop_table("case_catalog")
