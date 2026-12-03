"""Версии состава сборки, а не состояние отдельно установленных служб."""
import json
import re
import tomllib
from importlib import metadata
from pathlib import Path

SEMVER = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", re.ASCII)
MODULE_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}", re.ASCII)
MANIFEST_PATH = Path(__file__).resolve().parents[2] / "versions.json"
PACKAGE_PATH = Path(__file__).resolve().parents[1] / "pyproject.toml"


def valid_version(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 64 and SEMVER.fullmatch(value) is not None


def _package_version() -> str:
    try:
        value = metadata.version("test-portal")
        if valid_version(value):
            return value
    except metadata.PackageNotFoundError:
        pass
    try:
        value = tomllib.loads(PACKAGE_PATH.read_text(encoding="utf-8"))["project"]["version"]
        if valid_version(value):
            return value
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return "0.0.0"


def get_version_info() -> dict:
    """Read only the build's manifest; standalone API reports only its own package."""
    try:
        with MANIFEST_PATH.open("rb") as stream:
            raw = stream.read(32_769)
        data = json.loads(raw) if len(raw) <= 32_768 else None
        if isinstance(data, dict) and valid_version(data.get("release")):
            modules = data.get("modules")
            if (isinstance(modules, dict) and "portal-api" in modules
                    and all(isinstance(key, str) and MODULE_NAME.fullmatch(key) and valid_version(value)
                            for key, value in modules.items())):
                return {"release": data["release"], "modules": modules}
    except (OSError, ValueError):
        pass
    version = _package_version()
    return {"release": version, "modules": {"portal-api": version}}
