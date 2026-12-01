"""Host-side and container-side browser options; standard library only."""

import math


def validate_options(options):
    if not isinstance(options, dict):
        raise ValueError("Web options must be an object")
    if set(options) - {"expected_title", "expected_heading", "expected_ready", "timeout_seconds"}:
        raise ValueError("Unknown web option")
    result = {}
    for key, default in [("expected_title", "Stand Demo"), ("expected_heading", "Stand Demo"), ("expected_ready", "ready")]:
        value = options.get(key, default)
        if not isinstance(value, str) or not value or len(value) > 256:
            raise ValueError(f"{key} must be a nonempty string of at most 256 characters")
        result[key] = value
    timeout = options.get("timeout_seconds", 10)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 120:
        raise ValueError("timeout_seconds must be greater than 0 and at most 120")
    result["timeout_seconds"] = float(timeout)
    return result
