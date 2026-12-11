"""Shared Compose-based runner lifecycle and artifact contract (stdlib only)."""
import argparse
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request
import uuid
import xml.etree.ElementTree as ET

from contracts import common
from stands import stand


ROOT = Path(__file__).resolve().parent
ROLES = ("api", "web", "mobile", "load")


def configure(path):
    location, config = common.read_config(path)
    common.keys(config, ("schema_version", "role", "workspace", "base_url", "stand", "options"),
                ("allowed_targets", "log_push_url", "otlp_endpoint", "influx_url", "temporary", "readiness_path"))
    stand.version(config["schema_version"], "runner config")
    role = config["role"]
    if role not in ROLES:
        raise ValueError("unknown runner role")
    config["workspace"] = common.local_path(config["workspace"], location, external=True)
    config["base_url"] = common.address(config["base_url"], origin=role == "load")
    config["temporary"] = config.get("temporary", False)
    if type(config["temporary"]) is not bool:
        raise ValueError("temporary must be boolean")
    context = config["stand"]
    common.keys(context, ("target", "environment", "build_id", "source_sha"), ("profile_version",))
    for field in ("target", "build_id"):
        common.identifier(context[field], field)
    if context["environment"] not in ("dev", "test", "stage"):
        raise ValueError("expected stand environment dev, test or stage")
    if not isinstance(context["source_sha"], str) or not re.fullmatch(r"[0-9a-f]{40}", context["source_sha"]):
        raise ValueError("source_sha must be a full Git SHA")
    if "profile_version" in context and (type(context["profile_version"]) is not int or context["profile_version"] < 1):
        raise ValueError("profile_version must be a positive integer")
    config["options"] = importlib.import_module(f"runners.{role}.settings").validate_options(config["options"])
    if role == "load":
        from runners.load.settings import validate_exporters
        targets = config.get("allowed_targets")
        if not isinstance(targets, list) or not targets:
            raise ValueError("load requires a nonempty allowed_targets list")
        config["allowed_targets"] = {common.address(item, origin=True) for item in targets}
        if config["base_url"] not in config["allowed_targets"]:
            raise ValueError("load target is not on the allowlist")
        validate_exporters(config.get("otlp_endpoint", ""), config.get("influx_url", ""))
    elif config.keys() & {"allowed_targets", "otlp_endpoint", "influx_url"}:
        raise ValueError("load-only settings are not accepted by this runner")
    if config.get("log_push_url"):
        config["log_push_url"] = common.address(config["log_push_url"])
    default_probe = None if role == "mobile" else "/health"
    probe = config.get("readiness_path", default_probe)
    if role != "mobile" and (not isinstance(probe, str) or not re.fullmatch(r"/[A-Za-z0-9_/-]*", probe) or probe.startswith("//")):
        raise ValueError("readiness_path must be an absolute local HTTP path")
    if role == "mobile" and probe is not None:
        raise ValueError("the Appium runner checks /status itself")
    config["readiness_path"] = probe
    return config


def selected_build(config, path):
    if not path:
        return
    _, build = common.read_config(path)
    if (build.get("schema_version") != 1 or build.get("status") != "success"
            or any(build.get(key) != config["stand"][key] for key in ("target", "environment"))):
        raise ValueError("deployment must describe a successful build of the requested stand")
    versions = {item["id"]: item["sha"] for item in build["sources"]}
    if not versions or any(not re.fullmatch(r"[0-9a-f]{40}", value) for value in versions.values()):
        raise ValueError("deployment must include a frozen source snapshot")
    if config["role"] != "mobile":
        address = common.address(build["urls"]["baseUrl"], origin=config["role"] == "load")
        if config["role"] == "load" and address not in config["allowed_targets"]:
            raise ValueError("deployment URL is not an allowed load target")
        config["base_url"] = address
    config["stand"].update(build_id=common.identifier(build["build_id"], "build_id"),
                           source_sha=next(iter(versions.values())), sources=versions,
                           profile_version=build.get("profile_version"))
    if "images" in build:
        if not isinstance(build["images"], list) or not build["images"]:
            raise ValueError("deployment images must be a nonempty array")
        images = []
        for image in build["images"]:
            if not isinstance(image, dict) or not isinstance(image.get("id"), str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image["id"]):
                raise ValueError("deployment contains an invalid image identity")
            digests = image.get("repo_digests", [])
            if not isinstance(digests, list) or not all(isinstance(ref, str) for ref in digests):
                raise ValueError("deployment contains invalid registry digests")
            images.append({"id": image["id"], "repo_digests": digests})
        config["stand"]["images"] = images


def docker_env():
    env = {key: val for key, val in os.environ.items() if not key.upper().startswith(("COMPOSE_", "RUN_"))}
    env.update(COMPOSE_DISABLE_ENV_FILE="1", COMPOSE_ANSI="never")
    return env


def daemon(env):
    endpoint = env.get("DOCKER_HOST") if not env.get("DOCKER_CONTEXT") else None
    if not endpoint:
        args = [env["DOCKER_CONTEXT"]] if env.get("DOCKER_CONTEXT") else []
        endpoint = subprocess.check_output(["docker", "context", "inspect", *args, "--format", "{{.Endpoints.docker.Host}}"],
                                           env=env, text=True, timeout=15).strip()
    if not endpoint.startswith(("unix:///", "npipe:////./pipe/")):
        raise ValueError("only a local Docker Engine is supported")
    if subprocess.check_output(["docker", "info", "--format", "{{.OSType}}"], env=env, text=True, timeout=15).strip() != "linux":
        raise ValueError("a Linux Docker Engine is required")


def project(config):
    identity = hashlib.sha256(os.path.normcase(str(config["workspace"])).encode()).hexdigest()[:12]
    return ("temp-" if config["temporary"] else "") + f"runner-{config['role']}-{identity}"


def service(config):
    return config["options"]["engine"] if config["role"] == "load" else config["role"]


def compose(config, run_id="check", directory=None):
    command = ["docker", "compose", "--project-name", project(config), "--project-directory", str(ROOT), "-f", str(ROOT / "compose.yaml")]
    env = docker_env()
    env.update(RUN_TARGET=config["base_url"], RUN_ID=run_id, RUN_OUTPUT_DIR=str(directory or config["workspace"]),
               RUN_OPTIONS=json.dumps(config["options"], ensure_ascii=True, allow_nan=False),
               RUN_OTLP_ENDPOINT=config.get("otlp_endpoint", ""), RUN_INFLUX_URL=config.get("influx_url", ""))
    return command, env


def marker(config, *, install=False):
    root = config["workspace"]
    path = common.local_path(".runner-role.json", root)
    expected = {"schema_version": 1, "workspace": str(root), "role": config["role"], "project": project(config)}
    if path.is_file():
        if stand.read_json(path) != expected:
            raise ValueError("runner installation identity changed")
    elif install:
        if root.exists() and any(root.iterdir()):
            raise ValueError("nonempty runner workspace without a role marker")
        root.mkdir(parents=True, exist_ok=True)
        common.write_json(path, expected)
    else:
        raise ValueError("runner not installed, use install first")
    return root


def run_path(config, run_id):
    marker(config)
    if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ValueError("valid run ID required")
    return common.local_path(run_id, config["workspace"] / "runs")


def checks_from(path):
    data = stand.read_json(path)
    common.keys(data, ("checks",), ("metrics",))
    if not isinstance(data["checks"], list) or not data["checks"] or len(data["checks"]) > 100:
        raise ValueError("checks.json must include 1..100 checks")
    if "metrics" in data and not isinstance(data["metrics"], dict):
        raise ValueError("runner metrics must be an object")
    for entry in data["checks"]:
        common.keys(entry, ("name", "passed", "duration", "message"))
        if (not isinstance(entry["name"], str) or not entry["name"] or type(entry["passed"]) is not bool
                or type(entry["duration"]) not in (int, float) or not math.isfinite(entry["duration"])
                or entry["duration"] < 0 or not isinstance(entry["message"], str)):
            raise ValueError("invalid adapter check")
    return data


def reports(path, result, start_time):
    common.write_json(path / "results.json", result)
    cases = result["checks"]
    allure = path / "allure-results"
    allure.mkdir(exist_ok=True)
    suite = ET.Element("testsuite", name=result["role"], tests=str(len(cases)), failures=str(result["failures"]))
    for case in cases:
        duration = case["duration"]
        name = clean_text(case["name"])
        message = clean_text(case["message"])
        node = ET.SubElement(suite, "testcase", name=name, time=f"{duration:.3f}")
        if not case["passed"]:
            ET.SubElement(node, "failure", message=message).text = message
        uid = uuid.uuid4().hex
        broken = result["status"] in ("error", "cancelled")
        status = "passed" if case["passed"] else "broken" if broken else "failed"
        common.write_json(allure / f"{uid}-result.json", {"uuid": uid,
            "name": name if case["passed"] else ("🧪 среда/исполнитель · " if broken else "❔ не разобрано · ") + name,
            "fullName": f"{result['role']}:{name}", "status": status,
            "statusDetails": {"message": message}, "stage": "finished", "start": start_time,
            "stop": start_time + int(duration * 1000), "labels": [{"name": "suite", "value": result["role"]}]})
    ET.ElementTree(suite).write(path / "junit.xml", encoding="utf-8", xml_declaration=True)
    summary = (f"# {result['role']} · {result['run_id']}\n\nСтатус **{result['status']}**. "
               f"Успешно {len(cases) - result['failures']} из {len(cases)}.\n\n"
               f"Сборка `{result['stand']['build_id']}`, окружение `{result['stand']['environment']}`.\n\n")
    (path / "report.md").write_text(summary + "\n".join(f"- {'PASS' if c['passed'] else 'FAIL'} {clean_text(c['name'])}"
                                   for c in cases) + "\n", encoding="utf-8")


def clean_text(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", " ", value)


def stop_container(config, run_id, env):
    expected_name = project(config) + "-" + run_id
    found = subprocess.run(["docker", "container", "inspect", "--format", "{{json .}}", expected_name],
                           capture_output=True, text=True, env=env, timeout=15)
    if found.returncode:
        return
    data = json.loads(found.stdout)
    if data.get("Config", {}).get("Labels", {}).get("com.docker.compose.project") != project(config):
        raise ValueError("refusing to stop a container outside this runner project")
    if data.get("State", {}).get("Running"):
        subprocess.run(["docker", "stop", "--time", "12", data["Id"]], env=env, timeout=25, check=True)


def run(config, confirmation):
    if config["role"] == "load" and (not confirmation or common.address(confirmation, origin=True) != config["base_url"]):
        raise ValueError("explicit --confirm-target matching the allowed load origin is required")
    run_id = uuid.uuid4().hex
    path = run_path(config, run_id)
    command, env = compose(config, run_id, path)
    daemon(env)
    path.mkdir(parents=True)
    started = time.time()
    result = {"schema_version": 1, "role": config["role"], "adapter": service(config), "run_id": run_id,
              "status": "running", "stand": config["stand"], "target_url": config["base_url"], "started_at": common.now()}
    common.write_json(path / "results.json", result)
    print(f"run_id={run_id} output={path}", flush=True)
    log = path / "runner.log"
    def emit(message, level="info"):
        common.emit(log, config["stand"]["environment"], config["role"], run_id, message,
                    level=level, push_url=config.get("log_push_url"))
    emit("runner started")
    error = None
    data = None
    status = "error"
    try:
        probe = config["readiness_path"]
        if probe:
            request = urllib.request.Request(config["base_url"] + probe, headers={"X-Run-ID": run_id})
            with common.open_url(request) as response:
                if response.status != 200:
                    raise ValueError("stand readiness probe did not return HTTP 200")
        timeout = max(120, config["options"].get("duration_seconds", 0) + 65)
        with (path / "adapter.log").open("wb") as output:
            child = subprocess.run(command + ["run", "--rm", "-T", "--no-deps", "--name", project(config) + "-" + run_id, service(config)],
                                   env=env, stdout=output, stderr=subprocess.STDOUT, timeout=timeout)
        data = checks_from(path / "checks.json")
        failed = any(not case["passed"] for case in data["checks"])
        if child.returncode == int(failed):
            status = "failed" if failed else "success"
        elif child.returncode != 2 or not failed:
            error = f"adapter exited with {child.returncode}; see adapter.log"
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        try:
            stop_container(config, run_id, env)
        except (subprocess.SubprocessError, OSError, ValueError):
            emit("could not verify stop of the test container", "warning")
        status = "cancelled"
        error = "runner cancelled or timed out"
    except (stand.StandError, OSError, ValueError, TypeError, KeyError) as exc:
        error = f"runner could not collect a complete result: {exc}"
    if (path / ".cancel").exists():
        status, error = "cancelled", "operator stopped the runner"
    data = data or {"checks": []}
    if error:
        data["checks"].append({"name": "executor", "passed": False, "duration": 0, "message": error})
        if status != "cancelled":
            status = "error"
    result.update(data, status=status, finished_at=common.now(), duration=time.time() - started,
                  failures=sum(not case["passed"] for case in data["checks"]))
    reports(path, result, int(started * 1000))
    try:
        with (path / "reporter.log").open("wb") as output:
            reporter = subprocess.run(command + ["run", "--rm", "-T", "--no-deps", "report"], env=env,
                                      stdout=output, stderr=subprocess.STDOUT, timeout=180)
        if reporter.returncode not in (0, 1) or not (path / "allure-report.html").is_file():
            raise ValueError("Allure report generation failed; see reporter.log")
        result["allure"] = "allure-report.html"
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        result.update(status="error", report_error=str(exc))
        with (path / "report.md").open("a", encoding="utf-8") as stream:
            stream.write("\nИтог не принят: не удалось создать отчет Allure.\n")
    common.write_json(path / "results.json", result)
    emit(f"runner {result['status']}", "info" if result["status"] == "success" else "error")
    return {"success": 0, "failed": 1}.get(result["status"], 2)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("action", choices=("check", "install", "update", "run", "status", "logs", "stop"))
    parser.add_argument("--deployment", help="receipt from a ready stand; transferable as a JSON file")
    parser.add_argument("--confirm-target", help="exact allowlisted URL for an explicitly started load run")
    parser.add_argument("--run-id")
    args = parser.parse_args(argv)
    try:
        config = configure(args.config)
        command, env = compose(config)
        if args.action == "check":
            subprocess.run(command + ["config", "--quiet"], env=env, check=True, timeout=30)
        elif args.action in ("install", "update"):
            daemon(env)
            marker(config, install=args.action == "install")
            subprocess.run(command + ["build", "--pull", service(config), "report"], env=env, check=True, timeout=1800)
        elif args.action == "run":
            selected_build(config, args.deployment)
            return run(config, args.confirm_target)
        else:
            path = run_path(config, args.run_id)
            result = stand.read_json(path / "results.json")
            if args.action == "status":
                print(json.dumps(result, ensure_ascii=False, indent=2))
            elif args.action == "logs":
                print((path / "runner.log").read_text(encoding="utf-8"), end="")
            elif result["status"] == "running":
                daemon(env)
                (path / ".cancel").touch()
                stop_container(config, args.run_id, env)
        return 0
    except (stand.StandError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"runner: {exc}", file=sys.stderr)
        return 2
