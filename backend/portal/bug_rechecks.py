"""Перепроверка по выделенному набору pytest. История выводится только в индексе Portal."""
import json
import re
from dataclasses import dataclass

import yaml
from sqlalchemy import select

from .config import artifacts_dir
from .models import Run


@dataclass(frozen=True)
class Attempt:
    run_id: str
    revision: str
    tests: str
    failed: frozenset[str]
    allure: bool


def _attempt(root, run, rule, reference):
    """Нужны все варианты, каждый с точным отказом либо успешный."""
    directory = (root / run.path).resolve()
    if not directory.is_relative_to(root.resolve()) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]+", run.id):
        return None
    manifest = yaml.safe_load((directory / "run.yaml").read_bytes())
    if (manifest.get("tests") or {}).get("dirty"):
        return None
    commits = (manifest.get("product") or {}).get("commits") or {}
    revision = commits.get(rule["component"]) or (rule.get("original_commit") if reference else None)
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{7,64}", revision):
        return None
    rows = json.loads((directory / "results.json").read_bytes())["executions"]
    expected = set(rule["paths"])
    if len(rows) != len(expected) or {row["path"] for row in rows} != expected:
        return None
    failed = set()
    for row in rows:
        if row.get("gate"):
            return None
        if row["verdict"] == "passed":
            continue
        if row["verdict"] != "failed" or row.get("message", "").partition("\n")[0].strip() != rule["failure"]:
            return None
        failed.add(row["path"])
    if reference and failed != expected:
        return None
    report = any((folder / "allure-report.html").is_file()
                 for folder in (directory, artifacts_dir() / run.id))
    return Attempt(run.id, revision, run.tests_commit, frozenset(failed), report)


def _summary(attempts, paths):
    last = attempts[-1]
    comparable = [a for a in attempts if (a.revision, a.tests) == (last.revision, last.tests)]
    flaky = len({a.failed for a in comparable}) > 1
    if flaky:
        status = "Плавающий баг"
    elif last.failed == paths:
        status = "Стабильно воспроизводится" if len(comparable) > 1 else "Стабильность не оценена"
    else:
        status = "Требуется разбор"
    hits = sum(len(a.failed) for a in comparable)
    count = len(comparable) * len(paths)
    frequency = f"На сборке `{last.revision}` сбой подтвержден в {hits} из {count} проверок. Полных прогонов: {len(comparable)}."
    rows = []
    for attempt in reversed(attempts[1:]):
        run = attempt.run_id
        report = f"[Allure](/api/runs/{run}/allure)" if attempt.allure else "Отчет Allure отсутствует"
        verdict = (f"Воспроизвелся в {len(attempt.failed)} из {len(paths)} проверок"
                   if attempt.failed else "Не воспроизвелся в этом прогоне")
        rows.append(f"| `{attempt.revision}` | {verdict} | [{run}](/runs/{run}) · {report} |")
    intro = ""
    if not last.failed:
        first = next(i for i in range(len(attempts)-1, 0, -1) if attempts[i-1].failed)
        if first < len(attempts)-1:
            intro = f"По проверенным сборкам сбой перестал воспроизводиться с коммита `{attempts[first].revision}`. "
        intro += "Баг остается открытым до проверки исходной сборки и условий стенда.\n\n"
    return status, frequency, intro + "| Коммит | Результат | Прогон и отчет |\n|---|---|---|\n" + "\n".join(rows)


def recheck(session, project, fields, body):
    """Настройка рядом с вложениями включает пересчет только для конкретной открытой карточки."""
    if fields["restricted"] or not fields["run_id"] or fields["status"] not in {
            "Стабильно воспроизводится", "Плавающий баг", "Стабильность не оценена"}:
        return body
    folder = project.results / "bugs" / "attachments" / fields["id"]
    config = folder / "reproduction.json"
    if not config.is_file() or not config.resolve().is_relative_to((project.results / "bugs" / "attachments").resolve()):
        return body
    try:
        rule = json.loads(config.read_bytes())
        if not isinstance(rule, dict) or not rule.get("paths") or not rule.get("failure") or not rule.get("component"):
            return body
        ref = session.get(Run, fields["run_id"])
        if not ref or ref.project != project.code or ref.kind != "pytest" or not ref.started or not ref.stand_name:
            return body
        runs = session.scalars(select(Run).where(
            Run.project == project.code, Run.kind == ref.kind, Run.suite == ref.suite,
            Run.stand_name == ref.stand_name, Run.tests_branch == ref.tests_branch,
            Run.started >= ref.started, Run.finished.is_not(None), Run.gate_failed.is_(False),
            Run.tests_commit.is_not(None), Run.errors == 0, Run.skipped == 0, Run.no_checks == 0,
        ).order_by(Run.started, Run.id))
        attempts = []
        for run in runs:
            if run.id != ref.id and run.started <= ref.started:
                continue
            try:
                attempt = _attempt(project.results, run, rule, run.id == ref.id)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError):
                continue
            if attempt:
                attempts.append(attempt)
        if len(attempts) < 2 or attempts[0].run_id != ref.id:
            return body
        status, frequency, history = _summary(attempts, set(rule["paths"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError):
        # Неполная выгрузка не должна блокировать импорт других карточек.
        return body
    fields.update(status=status, run_id=attempts[-1].run_id)
    body = re.sub(r"(?m)^\| Статус \|.*$", f"| Статус | {status} |", body, count=1)
    body = re.sub(r"(?m)^\| Частота \|.*$", f"| Частота | {frequency} |", body, count=1)
    main, sep, notes = body.partition("\n## AI")
    return main.rstrip() + "\n\n## Автоматические перепроверки\n\n" + history + "\n" + sep + notes
