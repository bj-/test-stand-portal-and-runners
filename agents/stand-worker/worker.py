#!/usr/bin/env python3
"""Install and control a stand-template-v1 worker independently of the portal."""
from pathlib import Path
import argparse
import json
import os
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "local"))
import agent_local
from stands import stand, worker


def configure(workspace, args):
    # Validate before creating anything. Existing installations are immutable via
    # configure; operator edits remain private and are checked by the worker.
    token_source = worker.private_path(args.token_file, "token_file")
    secret = token_source.read_text(encoding="utf-8").strip()
    if len(secret) < 32 or any(ord(c) < 33 or ord(c) > 126 for c in secret):
        raise agent_local.AgentError("invalid token file")
    catalogs = json.loads(Path(args.catalogs).read_text(encoding="utf-8")) if args.catalogs else {}
    config = {"schema_version": 1, "portal_url": args.portal_url, "host_id": args.host,
              "token_file": str(workspace / "agent/token"),
              "work_root": str(workspace / "agent/work"), "catalogs": catalogs,
              "fetch": args.fetch, "poll_seconds": 2, "timeout": 900}
    if args.temporary:
        config["temporary"] = True
    worker.validate_config(config)
    if (workspace / "agent/config.json").exists():
        existing = agent_local.configuration(workspace)
        if existing != config or agent_local.token(workspace) != secret:
            raise agent_local.AgentError("already configured; existing config and token preserved")
        return
    if workspace.exists() and any(workspace.iterdir()):
        raise agent_local.AgentError("configure requires an empty private workspace")
    for relative in ("agent", "agent/work", "agent/refs"):
        (workspace / relative).mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(workspace / "agent/token", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(secret + "\n")
    agent_local.create_json(workspace / "agent/config.json", config)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("configure")
    setup.add_argument("--portal-url", required=True)
    setup.add_argument("--host", required=True)
    setup.add_argument("--token-file", required=True)
    setup.add_argument("--catalogs", help="private JSON mapping projects to repository catalogs")
    setup.add_argument("--fetch", action="store_true", help="explicitly allow fetching configured refs")
    setup.add_argument("--temporary", action="store_true", help="prefix this worker's disposable Docker projects with temp-")
    commands.add_parser("check")
    launch = commands.add_parser("start")
    launch.add_argument("--background", action="store_true")
    commands.add_parser("status")
    commands.add_parser("stop")
    args = parser.parse_args(argv)
    try:
        workspace = worker.private_path(str(Path(args.workspace).expanduser().absolute()), "workspace", directory=True)
        if args.command == "configure":
            configure(workspace, args)
            print("Worker configured; token preserved privately. Run check, then start.")
            return 0
        if args.command == "check":
            config = worker.validate_config(agent_local.configuration(workspace))
            worker.API(config)  # validates token without network requests
            print("Worker configuration and token: OK (no portal or Docker request).")
        elif args.command == "status":
            print(agent_local.describe(workspace))
        elif args.command == "stop":
            print(agent_local.stop(workspace))
        elif args.background:
            print(agent_local.start(workspace))
        else:
            return worker.main(["--config", str(workspace / "agent/config.json")])
        return 0
    except (OSError, ValueError, agent_local.AgentError, stand.StandError):
        print("Worker operation failed; inspect private configuration and state.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
