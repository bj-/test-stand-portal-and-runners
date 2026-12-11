"""Private JSON environments for installed project scripts."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "project_script_environments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project", sa.String(32), sa.ForeignKey("projects.code", ondelete="CASCADE"), nullable=False),
        sa.Column("script", sa.String(64), nullable=False),
        sa.Column("owner_login", sa.String(80), sa.ForeignKey("users.login", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("stand_id", sa.String(128), nullable=True),
        sa.Column("settings", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False),
        sa.ForeignKeyConstraint(["stand_id", "project"], ["stand_instances.id", "stand_instances.project"],
                                name="fk_script_environments_stand"),
    )
    op.create_index("ix_script_environments_scope", "project_script_environments", ["project", "script", "owner_login"])


def downgrade():
    op.drop_index("ix_script_environments_scope", table_name="project_script_environments")
    op.drop_table("project_script_environments")
