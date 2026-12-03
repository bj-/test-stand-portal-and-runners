"""Persist the pause of the deployed processes separately from build status."""
from alembic import op
import sqlalchemy as sa

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("stand_instances", sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("stand_instances", "paused")
