"""Иерархия каталога и детерминированный выбор исполняемых наборов."""
import json
import re
from collections import defaultdict
from pathlib import PurePosixPath


def folders(item, runner, meta):
    if item["tree"]:
        return [item["kind"], *item["tree"]]
    if runner != "newman":
        parts = item["selector"].split("::")
        file = PurePosixPath(parts[0])
        name = file.stem.removeprefix("test_").replace("_", " ")
        return [item["kind"], *file.parent.parts, *(meta.get("sections") or [name]), *parts[1:-1]]

    pieces = item["selector"].split("/")
    collection = item["source"].removesuffix(item["selector"] + ".request.yaml").rstrip("/").split("/")[-1]
    path = pieces[:-1]
    tags = item["tags"]
    security = next((t for t in tags if t.startswith("sg-")), None)
    group = None
    if path and re.fullmatch("pos|neg|data|security|sg-.*", path[-1], re.I):
        group = path.pop()
    if not group:
        group = ("Neg" if "negative" in tags else "Pos" if "positive" in tags else
                 "Data" if "data" in tags else "Прочие")
    # В части коллекций метод выделен в папку, в других он задан только в запросе.
    method = item["method"].upper()
    if path and path[-1].upper() == method:
        path.pop()
    if path and path[0].lower() == "api":
        endpoint = "/" + "/".join(path)
        path = [*path[1:2], endpoint]
    return ["API", collection, *path, method or "Без метода", security or group]


def plan(items, preferred=None):
    common = None
    for item in items:
        paths = {s["path"] for s in item["suites"] if not s["hidden"]}
        if paths:
            common = paths if common is None else common & paths
    if preferred and preferred not in (common or set()):
        raise ValueError("Набор не содержит все доступные тесты группы.")

    # Предпочитаем один набор на всю группу. Если общего нет, каждый раз берем
    # набор с максимальным числом еще не назначенных тестов.
    groups, skipped = {}, []
    remaining = {}
    for item in items:
        choices = [s for s in item["suites"] if not s["hidden"] and (not preferred or s["path"] == preferred)]
        if not choices:
            skipped.append(item["id"])
            continue
        if any(not s["destructive"] for s in choices):
            choices = [s for s in choices if not s["destructive"]]
        if not preferred and any(not s.get("partial") for s in choices):
            choices = [s for s in choices if not s.get("partial")]
        remaining[item["id"]] = (item, choices)
    while remaining:
        candidates = defaultdict(list)
        for item, choices in remaining.values():
            for suite in choices:
                candidates[suite["path"]].append((item, suite))

        def rank(path):
            pairs = candidates[path]
            suite = pairs[0][1]
            return (-len(pairs), suite["order"], PurePosixPath(path).stem not in (
                    "functional", "security", "full"), path)

        chosen = min(candidates, key=rank)
        groups[chosen] = candidates[chosen]
        for item, _ in groups[chosen]:
            del remaining[item["id"]]
    tasks = []
    for path, pairs in sorted(groups.items()):
        size = 0
        for item, suite in pairs:
            # Оставляем запас под ограничение ОС на одну переменную окружения pytest.
            n = len(json.dumps(item["selector"])) + 2
            if not size or len(tasks[-1]["items"]) >= 500 or size+n > 96000:
                size = 0
                tasks.append(dict(suite=path, name=suite["name"], gate=suite["gate"], destructive=False, items=[]))
            size += n
            tasks[-1]["items"].append(item)
            tasks[-1]["destructive"] |= suite["destructive"]
    return tasks, skipped, sorted(common or [])
