"""Build and inspect static targets from a trusted external installation manifest."""

from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


PACKAGE = Path(__file__).resolve().parents[2]
if str(PACKAGE) not in sys.path:
    sys.path.insert(0, str(PACKAGE))
from stands import stand


def _object(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label}: expected an object")
    return value


def _output(site, value, label, suffix):
    if not isinstance(value, str) or Path(value).is_absolute() or not value.endswith(suffix):
        raise ValueError(f"{label}: expected a root-relative {suffix} path")
    return site.site_file(value, label, optional=True)


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".stand-", delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            stream.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def _stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def build(site, name):
    """Export pinned local Git objects, build images, then replace build metadata."""
    cfg = _object(site.profile(name).get("build"), "build")
    output = _output(site, cfg.get("metadata"), "build metadata", ".build.json")
    entries = cfg.get("components")
    if not isinstance(entries, list) or not entries:
        raise ValueError("build.components: expected a nonempty list")
    components, seen = [], set()
    for entry in entries:
        entry = _object(entry, "build component")
        cid = stand.identifier(entry.get("id"), "build component ID")
        if cid in seen:
            raise ValueError("duplicate build component ID")
        seen.add(cid)
        repo = site.site_file(entry.get("repository"), "local repository", optional=True)
        if not repo.is_dir() or Path(stand.git(repo, "rev-parse", "--show-toplevel")).resolve() != repo.resolve():
            raise ValueError("build repository must be a local clone root")
        raw_ref = entry.get("ref")
        prefix = "refs/remotes/origin/"
        if isinstance(raw_ref, str) and raw_ref.startswith(prefix):
            branch = stand.ref_name("refs/heads/" + raw_ref.removeprefix(prefix))
            ref = prefix + branch.removeprefix("refs/heads/")
            commit = stand.git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
            if not stand.SHA.fullmatch(commit):
                raise ValueError("cached origin reference did not resolve to a full SHA")
        else:
            ref = stand.ref_name(raw_ref)
            commit = stand.resolve_ref(repo, ref)
        image = entry.get("image")
        if not isinstance(image, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:@-]*", image):
            raise ValueError("invalid build image")
        arguments = _object(entry.get("build_args", {}), "build_args")
        if any(not isinstance(k, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k)
               or not isinstance(v, str) or "\x00" in v for k, v in arguments.items()):
            raise ValueError("build_args: expected names and literal strings")
        target = entry.get("target")
        if target is not None:
            stand.identifier(target, "Docker build target")
        patch = None
        if entry.get("patch_context") is not None:
            patch = site.site_file(entry["patch_context"], "patch context", optional=True)
            if not patch.is_dir() or not (patch / "Dockerfile").is_file():
                raise ValueError("patch context must contain a Dockerfile")
        components.append((repo, {"name": cid, "ref": ref, "commit": commit, "image": image}, arguments, target, patch))
    with tempfile.TemporaryDirectory(prefix="static-stand-build-") as temporary:
        for repo, component, arguments, target, patch in components:
            context = Path(temporary) / component["name"]
            stand.export_commit(repo, component["commit"], context)
            image = component["image"]
            raw_image = image + "-raw" if patch is not None else image
            command = ["docker", "build", "-t", raw_image]
            if target is not None:
                command.extend(["--target", target])
            for key, value in arguments.items():
                command.extend(["--build-arg", f"{key}={value}"])
            subprocess.run([*command, str(context)], check=True)
            if patch is not None:
                subprocess.run(["docker", "build", "--build-arg", f"BASE={raw_image}", "-t", image, str(patch)], check=True)
    result = {"stand": name, "built": _stamp(), "built_on": "local",
              "components": [component for _, component, _, _, _ in components]}
    _write(output, result)
    return result


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def info(site, name):
    """Inspect Compose and only the HTTP probes explicitly configured for this target."""
    cfg = _object(site.profile(name).get("info"), "info")
    output = _output(site, cfg.get("output"), "info output", ".info.json")
    services = cfg.get("services")
    if not isinstance(services, list) or not services:
        raise ValueError("info.services: expected a nonempty list")
    for service in services:
        stand.identifier(service, "Compose service")
    probes = cfg.get("probes", [])
    if not isinstance(probes, list):
        raise ValueError("info.probes: expected a list")
    for probe in probes:
        probe = _object(probe, "probe")
        url = urlsplit(stand.string(probe.get("url"), "probe URL"))
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.fragment:
            raise ValueError("probe URL: expected an HTTP(S) URL without credentials or fragment")
        stand.string(probe.get("name"), "probe name")
    metadata = {}
    if cfg.get("metadata") is not None:
        path = _output(site, cfg["metadata"], "build metadata", ".build.json")
        if path.exists():
            metadata = _object(json.loads(path.read_text(encoding="utf-8-sig")), "build metadata")
    command, env = site.compose(name, ["ps", "-a", "--format", "json"])
    raw = subprocess.run(command, env=env, check=True, capture_output=True, text=True).stdout.strip()
    items = json.loads(raw) if raw.startswith("[") else [json.loads(line) for line in raw.splitlines() if line.strip()]
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ValueError("invalid Compose ps JSON")
    health = []
    for service in services:
        rows = [item for item in items if item.get("Service") == service]
        ok = bool(rows) and all(item.get("State") == "running" and item.get("Health", "") in ("", "healthy") for item in rows)
        detail = "; ".join(str(item.get("State", "unknown")) +
                           (", " + str(item["Health"]) if item.get("Health") else "") for item in rows) or "missing"
        health.append({"name": f"container {service}", "ok": ok, "detail": detail})
    if probes:
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        for probe in probes:
            try:
                with opener.open(Request(probe["url"], method="GET"), timeout=10) as response:
                    status = response.status
                check = {"name": probe["name"], "ok": 200 <= status < 300, "detail": f"HTTP {status}"}
            except HTTPError as exc:
                check = {"name": probe["name"], "ok": False, "detail": f"HTTP {exc.code}"}
            except (OSError, URLError):
                check = {"name": probe["name"], "ok": False, "detail": "probe unavailable"}
            health.append(check)
    result = {"stand": name, "built": metadata.get("built"), "built_on": metadata.get("built_on"),
              "checked": _stamp(), "components": metadata.get("components") or [], "health": health}
    _write(output, result)
    return result
