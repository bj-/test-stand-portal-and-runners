"""Факты одного выполнения. Отдельно от каталога, без запуска JS."""
import base64
import json
import math
import mmap
import re
from urllib.parse import urlsplit

from .ai_guard import in_restricted_dir, strip_blocks

MASK = "[скрыто]"
SENSITIVE = re.compile(
    r"pass(word|wd)?|secret|token|cookie|session|authorization|api.?key|signature|credential|"
    r"private.?key|access.?key|\bsid\b|email|phone|парол|токен|секрет", re.I)
BEARER = re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9+/_.=-]+|\beyJ[\w-]+\.[\w-]+\.[\w-]+")
MAIL = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")
SAFE_HEADERS = {"content-type", "content-length", "accept", "cache-control", "vary", "allow", "content-encoding"}


def clean(text, limit=480):
    text = strip_blocks(str(text or ""))[:max(4096, limit + 1)]
    text = MAIL.sub(MASK, BEARER.sub(MASK, text))
    if SENSITIVE.search(text) and re.search(r"[:=]|has value", text, re.I):
        prop = re.match(r"^Property \[([\w.-]+):?\] has value", text)
        return f"Property [{prop[1]}] · {MASK}" if prop else MASK
    return text[:limit] + ("…" if len(text) > limit else "")


def address(url):
    try:
        parts = urlsplit(str(url or ""))
        host = parts.netloc.rsplit("@", 1)[-1]
        prefix = (parts.scheme + "://" if parts.scheme else "//") + host if host else ""
        query = "&".join(clean(pair.split("=", 1)[0], 80) + "=" + MASK
                         for pair in parts.query.split("&")[:40]) if parts.query else ""
        return clean(prefix + parts.path) + ("?" + query if query else "")
    except ValueError:
        return MASK


def body(raw, *, template=False):
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        if raw.startswith(("[скрыто", "[скрыт", "[masked", "[redacted")):
            return MASK
        if len(raw) > 262144:
            return "[тело больше 256 КиБ]"
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return "[тело не в формате JSON, см. Allure]"

    def filtered(value, depth=0):
        if depth >= 12:
            return "…"
        if isinstance(value, dict):
            return {clean(k, 100): MASK if SENSITIVE.search(k) else filtered(v, depth + 1)
                    for k, v in list(value.items())[:100]} | ({"…": "…"} if len(value) > 100 else {})
        if isinstance(value, list):
            return [filtered(v, depth + 1) for v in value[:100]] + (["…"] if len(value) > 100 else [])
        if isinstance(value, float) and not math.isfinite(value):
            return "…"
        if template and isinstance(value, str) and not re.fullmatch(r"\{\{[\w.-]+\}\}", value):
            return "…"
        return clean(value, 2048) if isinstance(value, str) else value

    value = json.dumps(filtered(raw), indent=2, ensure_ascii=False, allow_nan=False)
    return value[:24000] + ("\n… (показана часть)" if len(value) > 24000 else "")


def headers(raw):
    rows = []
    for line in str(raw or "").splitlines()[:60]:
        name, sep, value = line.partition(":")
        if sep and re.fullmatch(r"[\w-]{1,80}", name):
            rows.append(name + ": " + (clean(value.strip(), 256) if name.lower() in SAFE_HEADERS else MASK))
    return "\n".join(rows)


def exchange(entry):
    if not any(k in entry for k in ("request_body", "response_body", "request_headers", "response_headers")):
        return None
    sent = bool(entry.get("method") or entry.get("code"))
    return dict(method=clean(entry.get("method"), 16), url=address(entry.get("url")) if sent else "",
                code=entry.get("code") if type(entry.get("code")) is int else None,
                request=body(entry.get("request_body")) if sent else None,
                response=body(entry.get("response_body")) if entry.get("code") else None,
                request_headers=headers(entry.get("request_headers")) if sent else "",
                response_headers=headers(entry.get("response_headers")) if entry.get("code") else "",
                calls=[dict(method=clean(c.get("method"), 16), url=address(c.get("url")),
                            code=c.get("code") if type(c.get("code")) is int else None)
                       for c in (entry.get("subrequests") or [])[:60] if isinstance(c, dict)])


def load_entry(path, test):
    if not path or path.stat().st_size > 64 * 1024**2:
        return None
    entries = json.loads(path.read_bytes())["executions"]
    row = entries[test.position]
    if (row["path"] != test.path or row.get("verdict", "unknown") != test.verdict
            or row.get("code") != test.code or row.get("time_ms") != test.time_ms):
        return None
    return row


# Allure 3 single-file. Только data/test-results текущего запуска, без data/history и JS.
RECORD = re.compile(rb'd\("data/test-results/[a-zA-Z0-9_-]{1,128}\.json","')


def matching_result(data, test, source):
    if not source.endswith(".request.yaml"):
        module, name = test.path.split("::", 1)
        function, _, variant = name.partition("[")
        full = module.replace("/", ".") + "#" + function
    else:
        variant = ""
        collection = source.removesuffix(".request.yaml").removesuffix("/" + test.path).split("/")[-1]
        full = collection + "/" + test.path
    found = None
    for match in RECORD.finditer(data):
        end = data.find(b'"', match.end(), match.end() + 4 * 1024**2)
        if end < 0:
            return None
        result = json.loads(base64.b64decode(data[match.end():end], validate=True))
        if result.get("fullName") != full or result.get("isRetry"):
            continue
        if variant:
            values = [str(p.get("value", "")).strip("'\"") for p in result.get("parameters", [])]
            if variant != "-".join(values) + "]":
                continue
        if found is not None:
            return None
        found = result
    return found


def allure_steps(path, test, source, checks):
    if not path or not 0 < path.stat().st_size <= 256 * 1024**2:
        return None
    with path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        result = matching_result(data, test, source)
    if not result or any(label.get("value") == "sg-restricted" for label in result.get("labels", [])):
        return None
    steps = []
    asserted = {c["name"] for c in checks}

    def add(nodes, depth, stage):
        for node in nodes or []:
            if len(steps) >= 200 or depth > 8:
                return
            link = node.get("link") or {}
            image = link.get("contentType") == "image/png"
            if node.get("type") == "attachment" and not image:
                continue
            name = clean((link.get("name") or "Скриншот") if image else node.get("name"))
            if not name or (not image and name in asserted and not node.get("steps")):
                continue
            status = node.get("status")
            steps.append(dict(name=name, depth=depth, stage=stage, image=image,
                              status=status if status in ("passed", "failed", "broken", "skipped") else None))
            if (image and node.get("type") == "attachment" and not link.get("missed")
                    and link.get("ext") == ".png" and re.fullmatch(r"[0-9a-f]{32}", str(link.get("id")))):
                steps[-1]["screenshot"] = link["id"]
            add(node.get("steps"), depth + 1, stage)

    for stage in ("setup", "steps", "teardown"):
        add(result.get(stage), 0, stage)
    return steps


INVALID = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, OverflowError)


def screenshot(path, steps, image):
    """Читаем только встроенный PNG, привязанный к доступному шагу этого выполнения."""
    if not path or not any(step.get("screenshot") == image for step in steps):
        return None
    marker = f'd("data/attachments/{image}.png","'.encode()
    try:
        if not 0 < path.stat().st_size <= 256 * 1024**2:
            return None
        with path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            offset = data.find(marker)
            if offset < 0 or data.find(marker, offset + 1) >= 0:
                return None
            start = offset + len(marker)
            end = data.find(b'"', start, start + 16 * 1024**2 + 1)
            if end < 0:
                return None
            png = base64.b64decode(data[start:end], validate=True)
        if not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") or not png.endswith(b"IEND\xaeB\x60\x82"):
            return None
        width, height = int.from_bytes(png[16:20]), int.from_bytes(png[20:24])
        if width and height and width * height <= 64_000_000:
            return png
    except INVALID:
        pass
    return None


def evidence(test, source, results, allure):
    notes, checks, http, steps = [], [], None, None
    try:
        row = load_entry(results, test)
        if row is not None:
            if "sg-restricted" in (row.get("groups") or []) or in_restricted_dir(row["path"]):
                return {"notes": ["Данные закрыты."], "checks": [], "steps": [], "http": None}
            http = exchange(row)
            checks = [dict(name=clean(a.get("name")), status="skipped" if a.get("skipped") else
                           "passed" if a.get("ok") is True else "failed" if a.get("ok") is False else "unknown",
                           message=clean(a.get("message"), 700) if a.get("ok") is False else "")
                      for a in (row.get("assertions") or [])[:200] if isinstance(a, dict)]
            if len(row.get("assertions") or []) > 200:
                notes.append("Показаны первые 200 проверок.")
        else:
            notes.append("Нет совпадающей записи в results.json.")
    except INVALID:
        notes.append("Не удалось прочитать results.json.")
    try:
        steps = allure_steps(allure, test, source, checks)
    except INVALID:
        pass
    if steps is None:
        notes.append("В Allure нет доступного однозначного совпадения для этого выполнения.")
    elif len(steps) == 200:
        notes.append("Показаны первые 200 шагов.")
    return dict(notes=notes, checks=checks, steps=steps or [], http=http)
