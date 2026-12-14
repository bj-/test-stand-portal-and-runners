"""Agent-bound scheduler, retained execution history and administrator audit."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("scheduler_agents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("revoked", sa.Boolean(), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("last_seen_at", sa.DateTime()),
        sa.Column("actions", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    op.create_table("scheduler_tasks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("agent_id", sa.String(36), sa.ForeignKey("scheduler_agents.id"), nullable=False),
        sa.Column("action", sa.String(120), nullable=False),
        sa.Column("cron", sa.String(200), nullable=False),
        sa.Column("timezone", sa.String(100), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("retries", sa.Integer(), nullable=False),
        sa.Column("depends_on", sa.String(36), sa.ForeignKey("scheduler_tasks.id")),
        sa.Column("deleted_at", sa.DateTime()))
    op.create_index("ix_scheduler_tasks_agent_id", "scheduler_tasks", ["agent_id"])
    op.create_table("scheduler_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("task_id", sa.String(36), sa.ForeignKey("scheduler_tasks.id"), nullable=False),
        sa.Column("task_name", sa.String(120), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime()),
        sa.Column("finished_at", sa.DateTime()),
        sa.Column("exit_code", sa.Integer()),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("message", sa.String(1000), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False))
    op.create_index("ix_scheduler_runs_task_id", "scheduler_runs", ["task_id"])
    op.create_index("uq_scheduler_runs_active", "scheduler_runs", ["task_id"], unique=True,
                    sqlite_where=sa.text("status = 'running'"),
                    postgresql_where=sa.text("status = 'running'"))
    op.create_table("scheduler_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("actor", sa.String(200), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("target_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False))


def downgrade():
    op.drop_table("scheduler_audit")
    op.drop_table("scheduler_runs")
    op.drop_table("scheduler_tasks")
    op.drop_table("scheduler_agents")
