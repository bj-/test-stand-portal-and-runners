"""Stand sleep policy and gateway observation."""
from alembic import op
import sqlalchemy as sa

revision = "0029"
down_revision = "0028"
branch_labels = depends_on = None


def upgrade():
    op.create_table("stand_energy",
        sa.Column("project", sa.String(32), primary_key=True),
        sa.Column("stand", sa.String(200), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("minutes", sa.Integer(), nullable=False),
        sa.Column("wake_http", sa.Boolean(), nullable=False),
        sa.Column("wake_run", sa.Boolean(), nullable=False),
        sa.Column("activity", sa.DateTime(), nullable=False),
        sa.Column("heartbeat", sa.DateTime()),
        sa.Column("pinned", sa.DateTime()),
        sa.Column("requested", sa.DateTime()),
        sa.Column("connected", sa.Boolean(), nullable=False))


def downgrade():
    op.drop_table("stand_energy")
