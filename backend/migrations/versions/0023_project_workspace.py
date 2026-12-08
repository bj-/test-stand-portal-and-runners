"""Project descriptions, Markdown documents and stage associations."""
from alembic import op
import sqlalchemy as sa

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("description", sa.Text(), nullable=False, server_default=""))
    op.add_column("projects", sa.Column("title_override", sa.String(200), nullable=True))
    op.create_table(
        "project_documents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project", sa.String(32), sa.ForeignKey("projects.code"), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("source_url", sa.String(2048), nullable=False),
        sa.Column("markdown", sa.Text(), nullable=False),
        sa.UniqueConstraint("id", "project", name="uq_project_documents_id_project"),
    )
    op.create_index("ix_project_documents_project", "project_documents", ["project"])
    op.create_table(
        "project_stages",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project", sa.String(32), sa.ForeignKey("projects.code"), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.UniqueConstraint("id", "project", name="uq_project_stages_id_project"),
    )
    op.create_index("ix_project_stages_project", "project_stages", ["project"])
    op.create_table(
        "project_stage_documents",
        sa.Column("project", sa.String(32), primary_key=True),
        sa.Column("stage_id", sa.String(36), primary_key=True),
        sa.Column("document_id", sa.String(36), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["stage_id", "project"], ["project_stages.id", "project_stages.project"],
                                name="fk_project_stage_documents_stage", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["document_id", "project"], ["project_documents.id", "project_documents.project"],
                                name="fk_project_stage_documents_document", ondelete="CASCADE"),
    )


def downgrade():
    op.drop_table("project_stage_documents")
    op.drop_index("ix_project_stages_project", table_name="project_stages")
    op.drop_table("project_stages")
    op.drop_index("ix_project_documents_project", table_name="project_documents")
    op.drop_table("project_documents")
    op.drop_column("projects", "title_override")
    op.drop_column("projects", "description")
