"""Dependency-free input validation shared with the stand worker."""
import math
import re
from urllib.parse import urlsplit

DEFAULTS = {"engine": "k6", "vus": 1, "duration_seconds": 10,
            "max_error_rate": 0.0, "max_p95_ms": 1000.0}


def validate_options(options):
    if not isinstance(options, dict) or set(options) - set(DEFAULTS):
        raise ValueError("load options must be an object containing only supported keys")
    result = {**DEFAULTS, **options}
    if result["engine"] not in ("k6", "jmeter"):
        raise ValueError("engine must be k6 or jmeter")
    for key, low, high in (("vus", 1, 5), ("duration_seconds", 5, 60)):
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError(f"{key} must be an integer in {low}..{high}")
    for key, low, high in (("max_error_rate", 0, 1), ("max_p95_ms", 1, 60000)):
        value = result[key]
        if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"{key} must be a finite number in {low}..{high}")
    return result


def validate_origin(value):
    parsed = urlsplit(value)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.password or parsed.path or parsed.query
            or parsed.fragment or any(c.isspace() for c in value)
            or "\\" in value or parsed.port == 0
            or not re.fullmatch(r"[A-Za-z0-9.:-]+", parsed.hostname)):
        raise ValueError("RUN_TARGET must be a base http(s) origin without trailing slash")
    return parsed


def validate_run_id(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value):
        raise ValueError("RUN_ID must contain 1..64 letters, digits, underscores or hyphens")
    return value


def validate_exporters(otlp, influx):
    if otlp:
        parsed = urlsplit("http://" + otlp)
        if (not parsed.hostname or not parsed.port or parsed.path or parsed.query
                or parsed.fragment or parsed.username or parsed.password
                or any(c.isspace() for c in otlp) or "\\" in otlp
                or not re.fullmatch(r"[A-Za-z0-9.:-]+", parsed.hostname)):
            raise ValueError("RUN_OTLP_ENDPOINT must be host:port")
    if influx:
        parsed = urlsplit(influx)
        if (parsed.scheme != "http" or not parsed.hostname or not parsed.port
                or parsed.path != "/write" or parsed.query or parsed.fragment
                or parsed.username or parsed.password or "\\" in influx
                or any(c.isspace() for c in influx)
                or not re.fullmatch(r"[A-Za-z0-9.:-]+", parsed.hostname)):
            raise ValueError("RUN_INFLUX_URL must be http://host:port/write")
