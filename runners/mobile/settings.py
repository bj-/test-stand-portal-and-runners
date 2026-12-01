"""Explicit Appium session options; standard library only."""

import json
import math


def validate_options(options):
    if not isinstance(options, dict):
        raise ValueError("Mobile options must be an object")
    if set(options) - {"create_session", "capabilities", "timeout_seconds"}:
        raise ValueError("Unknown mobile option")
    create = options.get("create_session", False)
    if not isinstance(create, bool):
        raise ValueError("create_session must be a boolean")
    capabilities = options.get("capabilities", {})
    if not isinstance(capabilities, dict) or any(not isinstance(key, str) or not key for key in capabilities):
        raise ValueError("capabilities must be an object with nonempty string keys")
    try:
        capabilities = json.loads(json.dumps(capabilities, allow_nan=False))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("capabilities must contain JSON values") from None
    if create and not capabilities:
        raise ValueError("Explicit capabilities are required for create_session")
    if capabilities and not create:
        raise ValueError("Set create_session=true to use capabilities")
    timeout = options.get("timeout_seconds", 10)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 120:
        raise ValueError("timeout_seconds must be greater than 0 and at most 120")
    return {"create_session": create, "capabilities": capabilities, "timeout_seconds": float(timeout)}
