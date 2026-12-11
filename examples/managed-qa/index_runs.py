"""Auto-index QA results when Portal and the runner share a results directory."""

import json
import logging
from pathlib import Path
import re
from time import sleep

from sqlalchemy import select

from portal.config import artifacts_dir
from portal.db import SessionLocal
from portal.importer import ImportStats, import_run
from portal.models import Job, Run
from portal.registry import load_registry

PROJECT = "TEST-PORTAL-QA"
RUN_ID = re.compile(rf"{PROJECT}-(\d{{4}})(\d{{2}})\d{{2}}-\d{{6}}-(?:API|Web|Roles)")


def ready_result(results: Path, artifacts: Path, job: Job) -> Path | None:
    match = RUN_ID.fullmatch(job.run_id or "")
    if match is None or not (artifacts / job.run_id / "allure-report.html").is_file():
        return None
    run = results / "runs" / match[1] / match[2] / job.run_id
    if not run.resolve().is_relative_to(results.resolve()):
        return None
    files = [run / name for name in ("run.yaml", "results.json", "report.md")]
    if not all(path.is_file() and not path.is_symlink() for path in files):
        return None
    manifest = json.loads((run / "run.yaml").read_text(encoding="utf-8"))
    if (manifest["project"], manifest["id"], manifest["trigger"]["job"]) == (PROJECT, job.run_id, job.id):
        return run
    return None


def index_once(session):
    project = load_registry(session).get(PROJECT)
    if project.results is None:
        raise ValueError("Не настроен каталог результатов приемки")
    pending = session.scalars(select(Job).outerjoin(Run, Run.id == Job.run_id).where(
        Job.project == PROJECT, Job.kind == "run", Job.status.in_(("done", "failed")),
        Job.run_id.is_not(None), Run.id.is_(None),
    ).order_by(Job.id)).all()
    indexed = []
    for job in pending:
        try:
            directory = ready_result(project.results, artifacts_dir(), job)
            if directory is not None:
                with session.begin_nested():
                    import_run(session, project, directory, ImportStats())
                indexed.append(job.run_id)
        except Exception as error:
            # Не печатаем содержимое файла результата. Другие законченные задачи не блокируются.
            logging.warning("Не удалось прочитать задачу %s (%s)", job.id, type(error).__name__)
    session.commit()
    return indexed


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    while True:
        try:
            with SessionLocal() as session:
                for run_id in index_once(session):
                    logging.info("Прогон добавлен в портал: %s", run_id)
        except KeyboardInterrupt:
            return
        except Exception as error:
            logging.warning("Индекс приемки пока недоступен (%s)", type(error).__name__)
        sleep(3)


if __name__ == "__main__":
    main()
