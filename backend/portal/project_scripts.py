"""Установленные HTML-коллекции: файлы и разрешенные HTTP-проверки вне репозитория.

manifest.json: {project, title, description?, targets: [{base_url, routes:
[{method, path}]}]}. path абсолютный от origin; {id} заменяет ровно один сегмент.
Query допускается только в запросе. targets=[] подходит для локальных страниц.
Состояние сессий намеренно локально процессу: несколько workers требуют affinity.
"""
import base64
import binascii
import hashlib
import http.client
import http.cookiejar
import json
import os
import re
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from .auth import COOKIE, USER_ROLES, Principal, require, require_permission
from .config import artifacts_dir
from .db import get_session
from .permissions import RUN_CREATE
from .stands import _project

router = APIRouter(prefix="/api/projects")
readers = require(*USER_ROLES)
runners = require_permission(RUN_CREATE)
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
JAR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
HEADERS = {"content-type", "accept", "authorization", "api-key", "x-api-key",
           "accept-language", "installation_id"}
SECRET_HEADERS = {"authorization", "api-key", "x-api-key", "cookie"}
MAX_JSON = 6 * 1024 * 1024
MAX_BODY = MAX_RESPONSE = 4 * 1024 * 1024
MAX_HTML = 4 * 1024 * 1024
MAX_ZIP = 64 * 1024 * 1024
SESSION_TTL = 30 * 60
MAX_SESSIONS = 128
MAX_USER_SESSIONS = 8
MAX_JARS = 16
MAX_COOKIES = 128
TIMEOUT = 20
_state_lock = threading.Lock()
_network_slots = threading.BoundedSemaphore(8)


def invalid(message="неверный запрос"):
    raise HTTPException(422, message)


def _object(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or not set(required) <= set(value):
        invalid()
    return value


def _string(value, limit, *, empty=True):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value):
        invalid()
    try:
        value.encode("utf-8")
    except UnicodeError:
        invalid("неверная строка UTF-8")
    return value


def _path(value, *, template=False):
    _string(value, 4096, empty=False)
    if not value.startswith("/") or value.startswith("//") or any(c in value for c in "\\?#"):
        invalid("неверный путь")
    try:
        decoded = urllib.parse.unquote(value, errors="strict")
    except (UnicodeError, ValueError):
        invalid("неверный путь")
    # Повторное декодирование upstream не должно менять границы или сегменты пути.
    if any(c in decoded for c in "\\?#%") or any(ord(c) < 33 or ord(c) == 127 for c in decoded):
        invalid("неверный путь")
    if decoded.count("/") != value.count("/") or any(s.split(";", 1)[0] in (".", "..") for s in decoded.split("/")):
        invalid("неверный путь")
    for segment in decoded.split("/"):
        if ("{" in segment or "}" in segment) and not (template and segment == "{id}"):
            invalid("неверный шаблон пути")
    return decoded


def _url(value):
    _string(value, 8192, empty=False)
    if any(ord(c) < 33 or ord(c) > 126 for c in value) or "\\" in value or "#" in value:
        invalid("неверный URL")
    try:
        parsed = urllib.parse.urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or not parsed.netloc or parsed.hostname.endswith(".")):
            invalid("неверный URL")
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        if not 1 <= port <= 65535:
            invalid("неверный порт")
    except ValueError:
        invalid("неверный URL")
    path = _path(parsed.path or "/")
    try:
        query = urllib.parse.unquote(parsed.query, errors="strict")
    except UnicodeError:
        invalid("неверный query")
    if any(ord(c) < 32 or ord(c) == 127 for c in query):
        invalid("неверный query")
    return (parsed.scheme, parsed.hostname.lower(), port), path, parsed


def _file(directory, name, cap):
    """Только обычный файл с фиксированным именем внутри реального каталога."""
    path = directory / name
    try:
        if path.is_symlink() or not path.is_file() or path.resolve().parent != directory or path.stat().st_size > cap:
            return None
        return path
    except OSError:
        return None


def _root():
    return Path(os.environ.get("PORTAL_PROJECT_SCRIPTS", artifacts_dir() / "project-scripts")).resolve()


@dataclass
class Package:
    identifier: str
    directory: Path
    manifest: dict
    digest: str
    targets: list


def _package(identifier, code):
    if not SLUG.fullmatch(identifier):
        raise HTTPException(404, "коллекция не найдена")
    root = _root()
    directory = root / identifier
    try:
        if directory.is_symlink() or not directory.is_dir() or directory.resolve().parent != root:
            raise ValueError()
        manifest = _file(directory, "manifest.json", 65536)
        if manifest is None:
            raise ValueError()
        raw = manifest.read_bytes()
        data = json.loads(raw)
        _object(data, ("project", "title", "description", "targets"), ("project", "title", "targets"))
        if data["project"] != code:
            raise ValueError()
        _string(data["title"], 160, empty=False)
        _string(data.get("description", ""), 2000)
        if not isinstance(data["targets"], list) or len(data["targets"]) > 32:
            raise ValueError()
        targets = []
        for target in data["targets"]:
            _object(target, ("base_url", "routes"), ("base_url", "routes"))
            origin, prefix, parsed = _url(target["base_url"])
            if parsed.query or not isinstance(target["routes"], list) or len(target["routes"]) > 256:
                raise ValueError()
            routes = []
            for route in target["routes"]:
                _object(route, ("method", "path"), ("method", "path"))
                if route["method"] not in METHODS:
                    raise ValueError()
                path = _path(route["path"], template=True)
                if prefix != "/" and path != prefix.rstrip("/") and not path.startswith(prefix.rstrip("/") + "/"):
                    raise ValueError()
                pattern = "/".join("[^/]+" if part == "{id}" else re.escape(part) for part in path.split("/"))
                routes.append((route["method"], re.compile(pattern + r"\Z")))
            targets.append((origin, routes))
        return Package(identifier, directory, data, hashlib.sha256(raw).hexdigest(), targets)
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, HTTPException):
        raise HTTPException(404, "коллекция не найдена") from None


def _get(session, code, identifier):
    _project(session, code)
    return _package(identifier, code)


@router.get("/{code}/scripts")
def list_scripts(code: str, principal: Principal = Depends(readers), session: Session = Depends(get_session)):
    _project(session, code)
    root = _root()
    try:
        # Не сканируем неограниченный каталог, заданный ошибочной установкой.
        names = []
        with os.scandir(root) as entries:
            for entry in entries:
                if len(names) >= 512:
                    break
                if SLUG.fullmatch(entry.name):
                    names.append(entry.name)
    except OSError:
        return []
    result = []
    for identifier in sorted(names):
        try:
            package = _package(identifier, code)
        except HTTPException:
            continue
        result.append({"id": identifier, "title": package.manifest["title"],
                       "description": package.manifest.get("description", ""),
                       "can_run": principal.permits(RUN_CREATE) and _file(package.directory, "index.html", MAX_HTML) is not None,
                       "can_download": _file(package.directory, "local.zip", MAX_ZIP) is not None})
    return result


SECURE_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _read(package, name, cap):
    path = _file(package.directory, name, cap)
    try:
        if path is None:
            raise OSError()
        with path.open("rb") as stream:
            data = stream.read(cap + 1)
        if len(data) > cap:
            raise OSError()
        return data
    except OSError:
        raise HTTPException(404, "файл не найден") from None


@router.get("/{code}/scripts/{identifier}/launch")
def launch(code: str, identifier: str, _=Depends(runners), session: Session = Depends(get_session)):
    package = _get(session, code, identifier)
    headers = {**SECURE_HEADERS, "Content-Security-Policy":
               "sandbox allow-scripts allow-downloads allow-modals; frame-ancestors 'self'; "
               "default-src 'none'; script-src 'unsafe-inline' data: blob:; style-src 'unsafe-inline'; "
               "img-src data: blob:; font-src data:; connect-src 'none'; frame-src 'none'; "
               "worker-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"}
    return Response(_read(package, "index.html", MAX_HTML), media_type="text/html", headers=headers)


@router.get("/{code}/scripts/{identifier}/download")
def download(code: str, identifier: str, _=Depends(readers), session: Session = Depends(get_session)):
    package = _get(session, code, identifier)
    return Response(_read(package, "local.zip", MAX_ZIP), media_type="application/zip",
                    headers={**SECURE_HEADERS, "Content-Disposition": f'attachment; filename="{identifier}.zip"'})


async def payload(request: Request):
    # Opaque iframe общается через parent: API принимает только same-origin JSON.
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site")
    # In a browser Fetch Metadata also covers TLS termination at the gateway.
    if (fetch_site not in (None, "same-origin") or origin == "null"
            or (origin and fetch_site is None and origin != str(request.base_url).rstrip("/"))):
        raise HTTPException(403, "нужен same-origin запрос")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "нужен application/json")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_JSON:
            raise HTTPException(413, "запрос слишком большой")
        chunks.append(chunk)
    try:
        value = json.loads(b"".join(chunks), parse_constant=lambda _: invalid())
    except (ValueError, UnicodeError, RecursionError):
        invalid("неверный JSON")
    return _object(value, value.keys() if isinstance(value, dict) else ())


@dataclass
class ScriptSession:
    owner: str
    code: str
    package: str
    digest: str
    expires: float
    jars: dict = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


_sessions: dict[str, ScriptSession] = {}


def _owner(principal, request):
    credential = request.headers.get("authorization") or request.cookies.get(COOKIE, "")
    return hashlib.sha256(f"{principal.name}\0{principal.role}\0{credential}".encode()).hexdigest()


def _cleanup():
    moment = time.monotonic()
    for key in list(_sessions):
        if _sessions[key].expires <= moment:
            del _sessions[key]


@router.post("/{code}/scripts/{identifier}/sessions")
def create_session(code: str, identifier: str, request: Request, principal: Principal = Depends(runners),
                   data=Depends(payload), session: Session = Depends(get_session)):
    _object(data, ())
    package = _get(session, code, identifier)
    if _file(package.directory, "index.html", MAX_HTML) is None:
        raise HTTPException(404, "файл не найден")
    owner = _owner(principal, request)
    with _state_lock:
        _cleanup()
        if len(_sessions) >= MAX_SESSIONS or sum(item.owner == owner for item in _sessions.values()) >= MAX_USER_SESSIONS:
            raise HTTPException(429, "слишком много сессий, дождитесь истечения")
        identifier_session = secrets.token_urlsafe(32)
        _sessions[identifier_session] = ScriptSession(owner, code, identifier, package.digest, time.monotonic() + SESSION_TTL)
    return {"id": identifier_session}


def _session(package, code, sid, principal, request):
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", sid):
        raise HTTPException(404, "сессия не найдена")
    with _state_lock:
        _cleanup()
        item = _sessions.get(sid)
        if (item is None or item.owner != _owner(principal, request) or item.code != code
                or item.package != package.identifier or item.digest != package.digest):
            raise HTTPException(404, "сессия не найдена")
    if not item.lock.acquire(blocking=False):
        raise HTTPException(429, "запрос уже выполняется")
    return item


def _headers(value):
    if not isinstance(value, dict) or len(value) > 32:
        invalid("неверные заголовки")
    result, seen = {}, set()
    for name, value in value.items():
        _string(name, 80, empty=False)
        _string(value, 8192)
        key = name.lower()
        if key not in HEADERS or key in seen or any(ord(c) < 32 or ord(c) > 126 for c in value):
            invalid("заголовок не разрешен")
        seen.add(key)
        result[name] = value
    if sum(len(k) + len(v) for k, v in result.items()) > 16384:
        invalid("заголовки слишком большие")
    return result


def _body(value, headers):
    _object(value, ("kind", "data", "fields", "files"), ("kind",))
    kind = value["kind"]
    content_type = None
    if kind == "none":
        _object(value, ("kind",))
        return None
    if kind == "json":
        _object(value, ("kind", "data"), ("kind", "data"))
        try:
            data = json.dumps(value["data"], ensure_ascii=False, allow_nan=False).encode()
        except (ValueError, UnicodeError, RecursionError):
            invalid("неверное JSON тело")
        content_type = "application/json"
    elif kind == "text":
        _object(value, ("kind", "data"), ("kind", "data"))
        try:
            data = _string(value["data"], MAX_BODY).encode()
        except UnicodeError:
            invalid()
        content_type = "text/plain; charset=utf-8"
    elif kind == "multipart":
        _object(value, ("kind", "fields", "files"), ("kind", "fields", "files"))
        fields, files = value["fields"], value["files"]
        if not isinstance(fields, dict) or len(fields) > 128 or not isinstance(files, list) or len(files) > 16:
            invalid("неверный multipart")
        boundary = "portal-" + secrets.token_hex(24)
        parts = []

        def quoted(text):
            _string(text, 200, empty=False)
            if any(ord(c) < 32 or ord(c) > 126 for c in text) or any(c in text for c in '\\"'):
                invalid("неверное имя multipart")
            return text

        for name, field_value in fields.items():
            parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{quoted(name)}"\r\n\r\n'
                          + _string(field_value, MAX_BODY) + "\r\n").encode())
        for file in files:
            _object(file, ("field", "filename", "type", "b64"), ("field", "filename", "type", "b64"))
            name, filename = quoted(file["field"]), quoted(file["filename"])
            file_type = quoted(file["type"])
            encoded = _string(file["b64"], MAX_JSON)
            try:
                decoded = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                invalid("неверный base64")
            parts.extend([(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"'
                           f'\r\nContent-Type: {file_type}\r\n\r\n').encode(), decoded, b"\r\n"])
        parts.append(f"--{boundary}--\r\n".encode())
        data = b"".join(parts)
        content_type = "multipart/form-data; boundary=" + boundary
        # Граница генерируется сервером, полученный Content-Type обязательно заменяем.
        for name in list(headers):
            if name.lower() == "content-type":
                del headers[name]
    else:
        invalid("неверный тип тела")
    if len(data) > MAX_BODY:
        raise HTTPException(413, "тело слишком большое")
    if not any(name.lower() == "content-type" for name in headers):
        headers["Content-Type"] = content_type
    return data


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _transport(method, url, headers, data, jar):
    """Нет proxy из окружения, редиректов, отключения TLS или журналирования payload."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
                                        urllib.request.HTTPCookieProcessor(jar))
    # urllib иначе добавляет User-Agent. Host/Content-Length и jar Cookie - только транспортные.
    opener.addheaders = []
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    started = time.monotonic()
    response = None
    try:
        try:
            response = opener.open(request, timeout=min(5, TIMEOUT))
        except urllib.error.HTTPError as error:
            response = error
        chunks, size = [], 0
        while True:
            if time.monotonic() - started > TIMEOUT:
                raise TimeoutError()
            chunk = response.read1(min(65536, MAX_RESPONSE + 1 - size))
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_RESPONSE:
                return {"error": "ответ превышает допустимый размер"}
            chunks.append(chunk)
        raw = b"".join(chunks)
        if len(response.headers) > 128 or sum(len(k) + len(v) for k, v in response.headers.items()) > 65536:
            return {"error": "слишком большие заголовки ответа"}
        visible_headers = [[k, v] for k, v in response.headers.items()
                           if k.lower() not in SECRET_HEADERS | {"set-cookie", "set-cookie2"}]
        result = {"status": response.code, "ms": round((time.monotonic() - started) * 1000), "size": size,
                  "headers": visible_headers,
                  "sentHeaders": [[k, "[скрыто]" if k.lower() in SECRET_HEADERS else v]
                                  for k, v in request.header_items()]}
        media_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if (not media_type or media_type.startswith("text/") or media_type.endswith(("+json", "+xml"))
                or media_type in {"application/json", "application/xml", "application/javascript"}):
            result["text"] = raw.decode("utf-8", errors="replace")
        else:
            result["b64"] = base64.b64encode(raw).decode("ascii")
        return result
    except (OSError, urllib.error.URLError, ValueError, http.client.HTTPException):
        return {"error": "не удалось выполнить запрос к разрешенному адресу"}
    finally:
        if response is not None:
            response.close()


@router.post("/{code}/scripts/{identifier}/sessions/{sid}/send")
def send(code: str, identifier: str, sid: str, request: Request, principal: Principal = Depends(runners),
         data=Depends(payload), session: Session = Depends(get_session)):
    package = _get(session, code, identifier)
    _object(data, ("method", "url", "headers", "body", "jar"), ("method", "url"))
    method = data["method"]
    if not isinstance(method, str) or method not in METHODS:
        invalid("метод не разрешен")
    origin, path, _ = _url(data["url"])
    if not any(origin == target and any(method == verb and pattern.fullmatch(path) for verb, pattern in routes)
               for target, routes in package.targets):
        raise HTTPException(403, "адрес или путь не разрешен установленной коллекцией")
    headers = _headers(data.get("headers", {}))
    body = _body(data.get("body", {"kind": "none"}), headers)
    jar_name = data.get("jar")
    if jar_name is not None and (not isinstance(jar_name, str) or not JAR.fullmatch(jar_name)):
        invalid("неверное имя cookie jar")
    item = _session(package, code, sid, principal, request)
    acquired = False
    try:
        if jar_name is not None and jar_name not in item.jars:
            if len(item.jars) >= MAX_JARS:
                raise HTTPException(429, "слишком много cookie jars")
            item.jars[jar_name] = http.cookiejar.CookieJar()
        jar = item.jars[jar_name] if jar_name is not None else http.cookiejar.CookieJar()
        jar.clear_expired_cookies()
        acquired = _network_slots.acquire(blocking=False)
        if not acquired:
            raise HTTPException(429, "слишком много одновременных запросов")
        result = _transport(method, data["url"], headers, body, jar)
        jar.clear_expired_cookies()
        cookies = list(jar)
        if len(cookies) > MAX_COOKIES or sum(len(c.name) + len(c.value) for c in cookies) > 65536:
            jar.clear()
            return {"error": "превышен лимит cookies, jar очищен"}
        result["cookies"] = sorted({cookie.name for cookie in cookies})
        return result
    finally:
        if acquired:
            _network_slots.release()
        item.lock.release()


@router.post("/{code}/scripts/{identifier}/sessions/{sid}/reset")
def reset(code: str, identifier: str, sid: str, request: Request, principal: Principal = Depends(runners),
          data=Depends(payload), session: Session = Depends(get_session)):
    package = _get(session, code, identifier)
    _object(data, ("prefix",))
    prefix = _string(data.get("prefix", ""), 64)
    item = _session(package, code, sid, principal, request)
    try:
        for name in list(item.jars):
            if name.startswith(prefix):
                del item.jars[name]
        return {"ok": True}
    finally:
        item.lock.release()
