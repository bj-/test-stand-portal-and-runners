"""Upgrade старого реестра и DDL PostgreSQL для связей этапов и документов."""
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations

BACKEND = Path(__file__).parent.parent


def test_workspace_migration_preserves_project_data_and_enforces_project_ownership(tmp_path):
    database = tmp_path / "workspace.db"
    environment = {**os.environ, "PORTAL_DATABASE_URL": f"sqlite:///{database.as_posix()}"}

    def migrate(*command):
        result = subprocess.run([sys.executable, "-m", "alembic", *command], cwd=BACKEND,
                                env=environment, capture_output=True, text=True, encoding="utf-8")
        assert result.returncode == 0, result.stderr

    migrate("upgrade", "0022")
    with sqlite3.connect(database) as db:
        db.execute("INSERT INTO projects(code,title,configuration,stand_data_bundle) VALUES (?,?,?,?)",
                   ("ONE", "Original", json.dumps({"environments": ["local"]}), json.dumps({"entries": []})))
        db.execute("INSERT INTO projects(code,title) VALUES ('TWO','Second')")
        before = db.execute("SELECT * FROM projects ORDER BY code").fetchall()
    migrate("upgrade", "head")
    migrate("check")
    with sqlite3.connect(database) as db:
        db.execute("PRAGMA foreign_keys=ON")
        assert db.execute("SELECT * FROM projects ORDER BY code").fetchall() == [row + ("", None) for row in before]
        db.execute("INSERT INTO project_documents(id,project,title,source_url,markdown) "
                   "VALUES ('one','ONE','Spec','https://example.invalid/a','# One'),"
                   "('two','TWO','Other','https://example.invalid/b','# Two')")
        db.execute("INSERT INTO project_stages(id,project,title,position) VALUES ('stage','ONE','Plan',0)")
        db.execute("INSERT INTO project_stage_documents(project,stage_id,document_id,position) VALUES ('ONE','stage','one',0)")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO project_stage_documents(project,stage_id,document_id,position) "
                       "VALUES ('ONE','stage','two',1)")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO project_stage_documents(project,stage_id,document_id,position) "
                       "VALUES ('TWO','stage','two',1)")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        db.execute("DELETE FROM project_documents WHERE id='one'")
        assert db.execute("SELECT * FROM project_stage_documents").fetchall() == []
    migrate("downgrade", "0022")
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT * FROM projects ORDER BY code").fetchall() == before
    migrate("upgrade", "head")
    migrate("check")


def test_workspace_migration_compiles_for_postgresql():
    filename = BACKEND / "migrations" / "versions" / "0023_project_workspace.py"
    spec = importlib.util.spec_from_file_location("workspace_migration", filename)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    output = io.StringIO()
    context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    with Operations.context(context):
        migration.upgrade()
        migration.downgrade()
    ddl = output.getvalue()
    assert "ADD COLUMN description TEXT DEFAULT '' NOT NULL" in ddl
    assert "UNIQUE (id, project)" in ddl
    assert "FOREIGN KEY(stage_id, project) REFERENCES project_stages (id, project) ON DELETE CASCADE" in ddl
    assert "FOREIGN KEY(document_id, project) REFERENCES project_documents (id, project) ON DELETE CASCADE" in ddl
    assert "DROP TABLE project_stage_documents" in ddl
