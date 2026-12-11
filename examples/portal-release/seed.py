"""Повторяемый seed отдельной БД кандидата; не читает конфигурацию рабочей установки."""
from datetime import datetime

from sqlalchemy import select

from fixture import ADMIN_TOKEN, BUG, PASSWORD, PROJECT, RUN, VIEWER_TOKEN
from portal.auth import hash_password, token_hash
from portal.db import SessionLocal
from portal.models import ApiToken, Bug, Project, Run, TestResult, User
from workspace_fixture import prepare_documents, seed_stage
from script_fixture import prepare_script


def seed(session):
    documents = prepare_documents()
    prepare_script(PROJECT)
    for role in ("admin", "tester", "developer", "viewer"):
        login = "release-" + role
        if session.get(User, login) is None:
            session.add(User(login=login, name="Release " + role, role=role,
                             password_hash=hash_password(PASSWORD), active=True,
                             must_change_password=False, password_change_suggested=False))
    for role, token in (("admin", ADMIN_TOKEN), ("viewer", VIEWER_TOKEN)):
        digest = token_hash(token)
        if session.get(ApiToken, digest) is None:
            session.add(ApiToken(token_hash=digest, name="release-" + role, role=role, active=True))
    project = session.get(Project, PROJECT)
    if project is None:
        project = Project(code=PROJECT, title="Portal release fixture", configuration={"environments": ["portal-release"]})
        session.add(project)
    project.configuration = {**project.configuration, "tests": str(documents), "documents_index": "sources.yaml"}
    session.flush()
    seed_stage(session, project, documents)
    if session.get(Run, RUN) is None:
        session.add(Run(id=RUN, project=PROJECT, suite="release-fixture", kind="smoke",
                        started=datetime(2026, 1, 1), finished=datetime(2026, 1, 1, 0, 0, 1),
                        stand_kind="permanent", tests=1, passed=1, checks=1,
                        path="release-fixture", source_hash="release-fixture-v1"))
    session.flush()
    if session.scalar(select(TestResult).where(TestResult.run_id == RUN)) is None:
        session.add(TestResult(run_id=RUN, position=1, path="fixture/health", name="Fixture health",
                               method="GET", url="http://fixture.invalid/health", code=200,
                               verdict="passed", gate=False, groups=[]))
    if session.get(Bug, BUG) is None:
        session.add(Bug(id=BUG, project=PROJECT, number=1, title="Synthetic release fixture",
                        severity="minor", status="closed", restricted=False, groups=[],
                        body="Только синтетические данные приемки.", source_hash="release-fixture-v1"))
    session.commit()


if __name__ == "__main__":
    with SessionLocal() as session:
        seed(session)
    print("Release fixture ready")
