"""Один срез истории каталога. Вердикты тестов и явно указанные связи с дефектами."""
from collections import defaultdict
from pathlib import PurePosixPath
import re

from sqlalchemy import or_, select

from .importer import RUN_LINK
from .models import Bug, CatalogCase, Job, Run, TestResult
from .test_catalog import private

RANK = {"passed": 0, "skipped": 1, "no-checks": 2, "unknown": 3, "error": 4, "failed": 5}


def bug_keys(body):
    """Только адресные поля шапки и первый столбец таблицы воспроизведения."""
    found, keys = "", set()
    header, table, fenced = True, False, False
    for line in body.splitlines():
        line = line.strip()
        if line.startswith(("```", "~~~")):
            fenced = not fenced
        if fenced:
            continue
        if line.startswith("##"):
            header, table = False, False
        if not line.startswith("|"):
            table = False
            continue
        parts = [s.strip().strip("`") for s in line.strip("|").split("|")]
        if len(parts) < 2:
            continue
        name = parts[0].casefold()
        if header and name == "найден":
            found = parts[1]
            for entry in re.split(r"[,;]", found):
                value = entry.strip().strip("`")
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9._/-]*\d[A-Za-z0-9._/-]*", value):
                    keys.add(value)
        elif name in ("тест", "автотест", "test", "id теста", "test id"):
            if len(parts) > 2 or parts[1].casefold() in ("операция", "прогон", "run"):
                table = True
            elif header:
                keys.add(parts[1])
        elif table and not re.fullmatch("[-: ]+", parts[0]):
            keys.add(parts[0])
    match = RUN_LINK.search(found)
    return (match[1] if match else None), keys


def related_bugs(session, code, aliases, executed):
    links = defaultdict(list)
    bugs = select(Bug.id, Bug.project, Bug.title, Bug.status, Bug.severity, Bug.body).where(
        Bug.restricted.is_(False), or_(Bug.project == code, Bug.body.contains("/runs/"+code+"-", autoescape=True))
    ).order_by(Bug.number.desc())
    for bug in session.execute(bugs):
        run, keys = bug_keys(bug.body)
        if bug.project != code and run not in executed:
            continue
        linked = set()
        for key in keys:
            choices = aliases.get(key, set())
            if run in executed:
                choices = choices & executed[run]
            if len(choices) == 1:
                linked.update(choices)
        for ident in linked:
            links[ident].append(dict(id=bug.id, title=bug.title, severity=bug.severity,
                                     status=bug.status, run=run))
    return links


def outcomes(session, code, snapshot, runner, targets):
    aliases, legacy = defaultdict(set), defaultdict(set)
    scopes = {}
    cases = select(CatalogCase.identity, CatalogCase.payload).where(
        CatalogCase.snapshot == snapshot, CatalogCase.identity != "")
    for ident, item in session.execute(cases):
        for key in (ident, item["selector"], item["source"], item["result"]):
            aliases[key].add(ident)
        for s in item["suites"]:
            suite = PurePosixPath(s["path"]).stem if runner == "newman" else ""
            legacy[suite, item["result"]].add(ident)
            for prefix, env in targets.items():
                if s["path"].startswith(prefix):
                    scopes[ident] = env

    # Не повторяем JSON задания на каждую строку большого прогона.
    runs = (select(Run.id, Run.suite, Run.started, Run.stand_name, Job.spec["env"].as_string(),
                   Job.spec["catalog_id"].as_string(), Job.spec["catalog_base"].as_string(),
                   Job.spec["catalog_members"])
            .outerjoin(Job, (Job.project == Run.project) & (Job.run_id == Run.id) & (Job.kind == "run"))
            .where(Run.project == code).order_by(Run.started.desc().nulls_last(), Run.id.desc()))
    lookup = {}
    for index, (rid, suite, when, stand, env, single, base, group) in enumerate(session.execute(runs)):
        explicit = None
        if single:
            explicit = {base: single}
        elif group is not None:
            explicit = {member["base"]: key for key, member in group.items()}
        lookup[rid] = (index, suite if runner == "newman" else "", when, env or stand, explicit)

    results = (select(TestResult.run_id, TestResult.path, TestResult.gate, TestResult.verdict)
               .join(Run, Run.id == TestResult.run_id).where(Run.project == code)
               .execution_options(yield_per=2000))
    executed, latest = defaultdict(set), {}
    for rid, path, gate, verdict in session.execute(results):
        if rid not in lookup or private(path):
            continue
        index, suite, when, env, explicit = lookup[rid]
        key = path.partition("[")[0] if runner == "pytest" else path
        if explicit is not None:
            ident = explicit.get(key)
        else:
            ids = legacy.get((suite, key))
            ident = next(iter(ids)) if ids and len(ids) == 1 and not gate else None
        if not ident or ident not in aliases:
            continue
        executed[rid].add(ident)
        if ident in scopes and scopes[ident] != env:
            continue
        old = latest.get(ident)
        if old and lookup[old["run"]][0] < index:
            continue
        verdict = verdict if verdict in RANK else "unknown"
        if old and old["run"] == rid:
            old["variants"] += 1
            if RANK[verdict] > RANK[old["verdict"]]:
                old["verdict"] = verdict
        else:
            latest[ident] = dict(verdict=verdict, run=rid, when=when, env=env, variants=1)
    return dict(latest=latest, bugs=related_bugs(session, code, aliases, executed))
