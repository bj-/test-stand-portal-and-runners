"""Host-side and container-side API options; standard library only."""

import math


def validate_options(options):
    if not isinstance(options, dict):
        raise ValueError("API options must be an object")
    if set(options) - {"expected_version", "readiness_seconds"}:
        raise ValueError("Unknown API option")
    version = options.get("expected_version", "1.0.0")
    if not isinstance(version, str) or not version or len(version) > 256:
        raise ValueError("expected_version must be a nonempty string of at most 256 characters")
    wait = options.get("readiness_seconds", 0)
    if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not math.isfinite(wait) or not 0 <= wait <= 300:
        raise ValueError("readiness_seconds must be between 0 and 300")
    return {"expected_version": version, "readiness_seconds": float(wait)}
