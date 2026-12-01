"""Shared validation and local diagnostics for independently installed roles."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

from stands import stand


def now():
    return datetime.now(timezone.utc).isoformat()


def keys(data, required, optional=()):
    if not isinstance(data, dict) or not set(required) <= data.keys() or data.keys() - set(required) - set(optional):
        raise ValueError(f"expected fields {', '.join(required)}; optional: {', '.join(optional)}")


def identifier(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", value):
        raise ValueError(f"{label} must be a lowercase installation identifier")
    return value


def address(value, *, origin=False):
    if not isinstance(value, str) or not value or any(ord(c) <= 32 for c in value) or "\\" in value:
        raise ValueError("HTTP(S) URL required")
    parsed = urllib.parse.urlsplit(value)
    port = parsed.port
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or port == 0 or "?" in value or "#" in value
            or (origin and parsed.path not in ("", "/"))):
        raise ValueError("HTTP(S) URL without credentials, query or fragment required")
    return value.rstrip("/")


def local_path(value, relative_to, *, external=False):
    if not isinstance(value, str) or not value.strip() or any(c in value for c in "\r\n\0"):
        raise ValueError("nonempty path required")
    original = (relative_to / value).absolute()
    if any(stand.is_link(p) for p in (original, *original.parents)):
        raise ValueError("symbolic links/junctions are not allowed for role paths")
    resolved = original.resolve()
    if external and (stand.contains(stand.SOURCE_ROOT, resolved) or stand.contains(resolved, stand.SOURCE_ROOT)):
        raise ValueError("role workspace must be outside the product checkout")
    return resolved


def read_config(path):
    path = Path(path).absolute()
    path = local_path(path.name, path.parent)
    return path.parent, stand.read_json(path)


def write_json(path, data):
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
        os.replace(tmp, path)
    finally:
        if tmp.is_file():
            tmp.unlink()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def open_url(request, timeout=5):
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(request, timeout=timeout)


def emit(log_path, environment, service, run_id, message, *, level="info", push_url=None):
    entry = dict(time=now(), run_id=run_id, environment=environment, service=service, level=level, message=message)
    line = json.dumps(entry, ensure_ascii=False)
    with log_path.open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")
    if push_url:
        timestamp = str(int(datetime.now(timezone.utc).timestamp() * 1_000_000_000))
        body = {"streams": [{"stream": {"environment": environment, "service": service, "level": level},
                              "values": [[timestamp, line]]}]}
        try:
            request = urllib.request.Request(push_url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            with open_url(request, timeout=2):
                pass
        except OSError:
            with log_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({**entry, "level": "warning", "message": "log forwarding unavailable"}) + "\n")
