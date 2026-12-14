"""Bounded Docker observations and durable resource ownership."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade():
    json_type = sa.JSON().with_variant(JSONB(), "postgresql")
    op.create_table(
        "infrastructure_snapshots",
        sa.Column("host_id", sa.String(128), primary_key=True),
        sa.Column("attempted_at", sa.DateTime(), nullable=False),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=False),
        sa.Column("last_attempt", json_type, nullable=False),
        sa.Column("last_success", json_type, nullable=True),
        sa.Column("build_cache", json_type, nullable=True),
    )
    op.create_table(
        "infrastructure_bindings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("host_id", sa.String(128), nullable=False),
        sa.Column("compose_project", sa.String(512), nullable=False),
        sa.Column("stand_id", sa.String(128), nullable=False),
        sa.Column("build_id", sa.String(128), sa.ForeignKey("stand_builds.id"), nullable=True),
        sa.Column("valid_from", sa.DateTime(), nullable=False),
        sa.Column("valid_until", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["stand_id", "host_id"], ["stand_instances.id", "stand_instances.target_host"],
                                name="fk_infrastructure_bindings_stand_host"),
    )
    op.create_index("ix_infrastructure_bindings_host_compose", "infrastructure_bindings", ["host_id", "compose_project"])
    op.create_table(
        "infrastructure_resource_owners",
        sa.Column("host_id", sa.String(128), primary_key=True),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("resource_id", sa.String(512), primary_key=True),
        sa.Column("binding_id", sa.Integer(), sa.ForeignKey("infrastructure_bindings.id"), nullable=False),
    )


def downgrade():
    op.drop_table("infrastructure_resource_owners")
    op.drop_index("ix_infrastructure_bindings_host_compose", table_name="infrastructure_bindings")
    op.drop_table("infrastructure_bindings")
    op.drop_table("infrastructure_snapshots")
