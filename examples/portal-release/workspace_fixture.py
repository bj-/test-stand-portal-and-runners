"""Отдельный Git-репозиторий с нейтральными документами кандидата."""

import os
import shutil
import subprocess
from pathlib import Path

from portal.config import ProjectConfig
from portal.models import ProjectDocument, ProjectStage, ProjectStageDocument
from portal.repository_documents import repository_documents

SOURCE = Path(__file__).resolve().parent / "documents"
DOCUMENTS = Path("/fixtures/documents")
STAGE = "portal-qa-release-stage"


def prepare_documents(target=DOCUMENTS):
    def git(*args):
        return subprocess.run(
            ["git", "-C", str(target), *args], check=True, capture_output=True, text=True,
            env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                 "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"},
        ).stdout.strip()

    if not (target / ".git").is_dir():
        git("init", "--quiet", "--initial-branch=main")
    names = sorted(path.name for path in SOURCE.iterdir() if path.suffix in {".md", ".yaml"})
    for name in names:
        shutil.copyfile(SOURCE / name, target / name)
    git("add", "--", *names)
    if git("status", "--porcelain", "--", *names):
        git("-c", "user.name=Release fixture", "-c", "user.email=fixture@localhost",
            "commit", "--quiet", "-m", "Синтетические документы для проверки портала", "--", *names)
    return target


def seed_stage(session, project, documents):
    config = ProjectConfig(project.code, project.title, None, tests=documents, documents_index="sources.yaml")
    ftt = next(document for document in repository_documents(config).values() if document.source_id == "ftt")
    if session.get(ProjectStage, STAGE) is None:
        session.add(ProjectStage(id=STAGE, project=project.code, title="Приемка релиза", position=1))
    # Как и обычный импорт Git-документа в этап, храним только ссылку, не Markdown.
    if session.get(ProjectDocument, ftt.id) is None:
        session.add(ProjectDocument(id=ftt.id, project=project.code, title=ftt.title, source_url=ftt.source_url, markdown=""))
    session.flush()
    if session.get(ProjectStageDocument, (project.code, STAGE, ftt.id)) is None:
        session.add(ProjectStageDocument(project=project.code, stage_id=STAGE, document_id=ftt.id, position=0))
