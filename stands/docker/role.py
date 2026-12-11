"""Install and operate a local or split Docker stand without a portal."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sys
import urllib.request
import uuid

from contracts import common
from stands import runtime, stand


def config(path, *, inputs=True):
    directory, value = common.read_config(path)
    common.keys(value, ("schema_version", "target", "environment", "profile_version", "runtime", "workspace",
                        "template", "catalog", "request"), ("exposure", "ports", "temporary", "log_push_url"))
    stand.version(value["schema_version"], "Docker role config")
    common.identifier(value["target"], "target")
    if value["environment"] not in ("dev", "test", "stage") or value["runtime"] not in ("local", "server"):
        raise ValueError("environment must be dev/test/stage and runtime local/server")
    if type(value["profile_version"]) is not int or value["profile_version"] < 1:
        raise ValueError("profile_version must be a positive integer")
    value["exposure"] = runtime.exposure_policy(value.get("exposure"))
    if (value["runtime"] == "server") != (value["exposure"] is not None):
        raise ValueError("explicit exposure is required only for the server runtime")
    value["workspace"] = common.local_path(value["workspace"], directory, external=True)
    value["temporary"] = value.get("temporary", False)
    if type(value["temporary"]) is not bool:
        raise ValueError("temporary must be boolean")
    if value.get("log_push_url"):
        value["log_push_url"] = common.address(value["log_push_url"])
    if not inputs:
        return value
    for key in ("template", "catalog", "request"):
        value[key] = stand.read_json(common.local_path(value[key], directory))
    template = stand.validate_template(value["template"])
    for entry in value["catalog"].get("repositories", []) if isinstance(value["catalog"], dict) else []:
        if isinstance(entry, dict) and "path" in entry:
            entry["path"] = str(common.local_path(entry["path"], directory))
    repositories = stand.validate_catalog(value["catalog"])
    selected, _ = stand.validate_request(template, value["request"], repositories)
    if value["environment"] != "dev" and any(not re.fullmatch(r"[0-9a-f]{40}", c["requested_ref"]) for c in selected):
        raise ValueError("test/stage require a full SHA for every component")
    if value.get("ports") is not None:
        runtime.reserved_ports(template, value["ports"])
    for component in selected:
        stand.resolve_ref(repositories[component["repository"]]["path"], component["requested_ref"])
    return value


def paths(cfg):
    root = cfg["workspace"]
    return root, runtime.safe_path(root, root / "builds", exists=False), runtime.safe_path(root, root / "active.json", exists=False)


def init(cfg):
    root, builds, _ = paths(cfg)
    marker = runtime.safe_path(root, root / ".docker-role.json", exists=False)
    identity = {"schema_version": 1, "target": cfg["target"], "environment": cfg["environment"], "workspace": str(root)}
    if marker.exists():
        if stand.read_json(marker) != identity:
            raise ValueError("workspace belongs to another Docker role")
    else:
        if root.exists() and any(root.iterdir()):
            raise ValueError("nonempty directory without a Docker role marker")
        root.mkdir(parents=True, exist_ok=True)
        common.write_json(marker, identity)
    builds.mkdir(exist_ok=True)
    return root


@contextmanager
def mutation(cfg):
    root = init(cfg)
    lock = runtime.safe_path(root, root / ".role.lock", exists=False)
    try:
        stream = lock.open("x", encoding="utf-8")
    except FileExistsError:
        raise ValueError("Docker role is locked; inspect the current operation") from None
    try:
        stream.write(str(os.getpid()))
        stream.close()
        yield
    finally:
        lock.unlink()


def build_dir(cfg, build_id):
    root, builds, _ = paths(cfg)
    return runtime.safe_path(root, builds / common.identifier(build_id, "build id"), exists=False)


def receipt(cfg, build_id):
    path = build_dir(cfg, build_id)
    file = runtime.safe_path(path, path / "deployment.json")
    result = stand.read_json(file)
    if (not isinstance(result, dict) or result.get("schema_version") != 1 or result.get("build_id") != build_id
            or result.get("target") != cfg["target"] or result.get("environment") != cfg["environment"]):
        raise ValueError("build does not belong to this installation")
    return path, result


def prepare(cfg, build_id, source_sha=None, component=None):
    path = build_dir(cfg, build_id)
    if bool(source_sha) != bool(component) or source_sha and not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        raise ValueError("--source-sha and --component require a full SHA and a component ID")
    request = cfg["request"]
    if source_sha:
        if cfg["environment"] != "dev":
            raise ValueError("event-selected source is only supported for the dev environment")
        components = {item["id"] for item in cfg["template"]["components"]}
        if component not in components:
            raise ValueError("component is not declared by the template")
        request = {**request, "components": {**request["components"],
                   component: {**request["components"].get(component, {}), "ref": source_sha}}}
    if path.exists():
        _, plan = receipt(cfg, build_id)
        if source_sha:
            snapshot = stand.read_json(path / "snapshot.json")
            if not any(c["id"] == component and c["sha"] == source_sha for c in snapshot["components"]):
                raise ValueError("build ID already owns a different source snapshot")
        return plan
    snapshot = stand.read_json(stand.prepare(cfg["template"], cfg["catalog"], request, path))
    plan = {"schema_version": 1, "target": cfg["target"], "environment": cfg["environment"], "build_id": build_id,
            "profile_version": cfg["profile_version"], "status": "prepared", "sources": snapshot["components"],
            "deployment": {"exposure": cfg["exposure"], "ports": cfg.get("ports"), "temporary": cfg["temporary"],
                           "image_only": cfg["environment"] == "stage"}}
    common.write_json(path / "deployment.json", plan)
    return plan


def activate(cfg, build_id, *, timeout, retry=False):
    _, _, active = paths(cfg)
    path, plan = receipt(cfg, build_id)
    log = runtime.safe_path(path, path / "role.log", exists=False)
    old = stand.read_json(active)["build_id"] if active.exists() else None
    if old and old != build_id and plan["deployment"]["ports"]:
        previous, _ = receipt(cfg, old)
        old_state = stand.read_json(runtime.safe_path(previous, previous / "execution.json"))
        if old_state["status"] != "stopped" and set(old_state.get("reserved_ports", {}).values()) & set(plan["deployment"]["ports"].values()):
            raise ValueError("stop the previous build before replacing it on the same reserved port")
    try:
        state = runtime.run(path, retry=retry, timeout=timeout, **plan["deployment"])
    except (OSError, stand.StandError, KeyboardInterrupt):
        state_path = runtime.safe_path(path, path / "execution.json", exists=False)
        if state_path.exists():
            state = stand.read_json(state_path)
            run_id = state["attempts"][-1]["id"]
            common.emit(log, cfg["environment"], "stand", run_id, "Docker stand failed", level="error",
                        push_url=cfg.get("log_push_url"))
        raise
    # A successful newer build becomes active. Other builds remain stoppable by explicit ID.
    plan = {**plan, "status": state["status"], "run_id": state["attempts"][-1]["id"],
            "urls": state.get("output_bindings", {}), "images": state["images"]}
    common.write_json(path / "deployment.json", plan)
    if plan["status"] == "success":
        common.write_json(active, {"schema_version": 1, "build_id": build_id})
        common.emit(log, cfg["environment"], "stand", plan["run_id"], "Docker stand ready", push_url=cfg.get("log_push_url"))
    else:
        common.emit(log, cfg["environment"], "stand", plan["run_id"], "Docker stand smoke failed; liveness passed",
                    level="warning", push_url=cfg.get("log_push_url"))
    return plan


def current(cfg, explicit=None):
    _, _, active = paths(cfg)
    if explicit:
        return explicit
    return stand.read_json(active)["build_id"] if active.exists() else "initial"


def status(cfg, build_id):
    path, plan = receipt(cfg, build_id)
    state_file = runtime.safe_path(path, path / "execution.json", exists=False)
    if state_file.exists():
        state = stand.read_json(state_file)
        plan = {**plan, "status": state["status"], "attempts": state["attempts"],
                "run_id": state["attempts"][-1]["id"], "urls": state.get("output_bindings", {})}
    return plan


def ready(cfg, build_id, health_path="/health"):
    plan = status(cfg, build_id)
    if plan["status"] != "success" or not plan.get("urls", {}).get("baseUrl"):
        raise ValueError("no ready build with a baseUrl output binding")
    endpoint = common.address(plan["urls"]["baseUrl"]) + health_path
    request = urllib.request.Request(endpoint, headers={"X-Run-ID": plan["run_id"]})
    with common.open_url(request) as response:
        if response.status != 200:
            raise ValueError("readiness probe did not return HTTP 200")
    return plan


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--build-id")
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("action", choices=("check", "install", "start", "update", "retry", "ready", "status", "logs", "stop"))
    parser.add_argument("--source-sha")
    parser.add_argument("--component")
    args = parser.parse_args(argv)
    try:
        cfg = config(args.config, inputs=args.action in ("check", "install", "update"))
        if args.action == "check":
            result = {"status": "valid", "target": cfg["target"], "runtime": cfg["runtime"], "environment": cfg["environment"]}
        elif args.action in ("status", "logs", "ready"):
            bid = current(cfg, args.build_id)
            result = ready(cfg, bid) if args.action == "ready" else status(cfg, bid)
            if args.action == "logs":
                directory = build_dir(cfg, bid)
                latest = result.get("attempts", [])[-1:]
                if latest:
                    print(runtime.safe_path(directory, directory / latest[0]["logs"]))
                return 0
        else:
            with mutation(cfg):
                bid = current(cfg, args.build_id)
                if args.action == "update" and args.build_id is None:
                    bid = "build-" + uuid.uuid4().hex
                if args.action in ("install", "update"):
                    result = prepare(cfg, bid, args.source_sha, args.component)
                if args.action in ("start", "update", "retry"):
                    result = activate(cfg, bid, timeout=args.timeout, retry=args.action == "retry")
                if args.action == "stop":
                    runtime.stop(receipt(cfg, bid)[0], timeout=args.timeout)
                    result = status(cfg, bid)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        if args.action in ("start", "update", "retry") and result["status"] != "success":
            return 2
        return 0
    except (stand.StandError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"docker role: {exc}", file=sys.stderr)
        return 2
