"""Last authenticated queue poll, independent of inventory and host liveness."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("api_tokens", sa.Column("last_claim", sa.DateTime()))
    op.add_column("api_tokens", sa.Column("claim_host", sa.String(128)))
    op.add_column("api_tokens", sa.Column("claim_capabilities", sa.JSON().with_variant(JSONB(), "postgresql")))
    op.add_column("api_tokens", sa.Column("agent_version", sa.String(32)))


def downgrade():
    for column in ("agent_version", "claim_capabilities", "claim_host", "last_claim"):
        op.drop_column("api_tokens", column)
