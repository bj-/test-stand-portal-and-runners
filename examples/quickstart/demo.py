"""Initialize and start a neutral stand without fetching product application sources."""
import argparse
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from contracts import common
from stands import stand
from stands.docker import role


def git(repo, *args):
    env = {key: val for key, val in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.check_output(["git", "-C", str(repo), "-c", f"core.hooksPath={os.devnull}",
        "-c", "user.name=Stand Demo", "-c", "user.email=stand-demo@localhost", "-c", "commit.gpgsign=false", *args],
        env=env, text=True, encoding="utf-8", timeout=30).strip()


def initialize(workspace, *, bind=None, advertise=None, port=None, temporary=False, stage_image=None, log_push_url=None):
    marker = workspace / ".quickstart-v1.json"
    if (bind is None) != (advertise is None):
        raise ValueError("use both --bind and --advertise-host for the server profile")
    if log_push_url:
        log_push_url = common.address(log_push_url)
    options = {"schema_version": 1, "bind": bind, "advertise": advertise, "port": port, "temporary": temporary,
               "log_push_url": log_push_url}
    workspace.mkdir(parents=True, exist_ok=True)
    source = workspace / "source"
    if not marker.exists():
        if any(workspace.iterdir()):
            raise ValueError("nonempty workspace without a quickstart marker")
        source.mkdir()
        files = ("app.py", "Dockerfile", "compose.yaml", "compose.stage.yaml")
        for name in files:
            shutil.copyfile(HERE / name, source / name)
        git(source, "init", "--initial-branch=dev", "--template=")
        git(source, "add", "--", *files)
        git(source, "commit", "-m", "Neutral stand fixture")
        common.write_json(marker, options)
    elif stand.read_json(marker) != options:
        raise ValueError("quickstart keeps existing settings; use a new workspace for another exposure or port")
    sha = git(source, "rev-parse", "--verify", "refs/heads/dev")
    base_url = f"http://{advertise or '127.0.0.1'}:{port or 18080}"
    def save_new(path, value):
        if not path.exists():
            common.write_json(path, value)
    save_new(workspace / "catalog.json", {"schema_version": 1, "repositories": [{"id": "demo", "path": "source", "components": ["app"]}]})
    template = stand.read_json(HERE / "template.json")
    save_new(workspace / "template.json", template)
    stage_template = {**template, "compose": {**template["compose"], "path": "compose.stage.yaml"},
                      "parameters": {"app_image": {"type": "string"}}}
    save_new(workspace / "template-stage.json", stage_template)
    for env in ("dev", "test", "stage"):
        if env == "stage" and stage_image is None:
            continue
        request = workspace / f"request-{env}.json"
        # Subsequent generation preserves fixed test/stage refs and settings.
        if not request.exists():
            common.write_json(request, {"schema_version": 1, "profile": "laptop", "components": {"app": {"ref": "dev" if env == "dev" else sha}},
                                       "parameters": {"app_image": stage_image} if env == "stage" else {}})
        cfg = {"schema_version": 1, "target": f"demo-{env}", "environment": env, "profile_version": 1,
               "runtime": "server" if bind and env == "dev" else "local", "workspace": f"stand-{env}",
               "template": "template-stage.json" if env == "stage" else "template.json", "catalog": "catalog.json",
               "request": request.name, "temporary": temporary}
        if bind and env == "dev":
            cfg["exposure"] = {"bind_ip": bind, "advertise_host": advertise}
        if port and env == "dev":
            cfg["ports"] = {"baseUrl": port}
        if log_push_url:
            cfg["log_push_url"] = log_push_url
        save_new(workspace / f"stand-{env}.json", cfg)
    for name in ("api", "web", "mobile", "k6", "jmeter"):
        path = workspace / f"runners-{name}.json"
        if path.exists():
            continue
        config = {"schema_version": 1, "role": "load" if name in ("k6", "jmeter") else name,
                  "workspace": f"runner-{name}", "base_url": "http://127.0.0.1:4723" if name == "mobile" else base_url,
                  "stand": {"target": "demo-dev", "environment": "dev", "build_id": "initial", "source_sha": sha},
                  "options": {}, "temporary": temporary}
        if config["role"] == "load":
            config["allowed_targets"] = [base_url]
            config["options"] = {"engine": name, "vus": 1, "duration_seconds": 8}
        if log_push_url:
            config["log_push_url"] = log_push_url
        common.write_json(path, config)
    return sha


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("action", choices=("configure", "up", "status", "stop"))
    parser.add_argument("--bind")
    parser.add_argument("--advertise-host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--temporary", action="store_true")
    parser.add_argument("--stage-image", help="previously tested image by registry digest")
    parser.add_argument("--log-push-url")
    args = parser.parse_args(argv)
    try:
        workspace = common.local_path(args.workspace, Path.cwd(), external=True)
        cfg = str(workspace / "stand-dev.json")
        if args.action in ("status", "stop"):
            return role.main(["--config", cfg, args.action])
        initialize(workspace, bind=args.bind, advertise=args.advertise_host, port=args.port,
                   temporary=args.temporary, stage_image=args.stage_image, log_push_url=args.log_push_url)
        if args.action == "configure":
            print(workspace)
            return 0
        value = role.config(cfg)
        with role.mutation(value):
            build = role.current(value)
            role.prepare(value, build)
            if role.status(value, build)["status"] != "success":
                role.activate(value, build, timeout=900)
        ready = role.ready(value, build)
        print(f"Ready: {ready['urls']['baseUrl']}")
        print(f"Deployment receipt: {role.build_dir(value, build) / 'deployment.json'}")
        return 0
    except (ValueError, OSError, stand.StandError, subprocess.SubprocessError, AttributeError) as exc:
        print(f"quickstart: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
