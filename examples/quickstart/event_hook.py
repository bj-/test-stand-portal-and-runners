"""Trusted hooks for the neutral example. No hook path or command comes from CI."""
import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from stands import stand
from stands.docker import role
from runners import runner


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stand-config", required=True)
    parser.add_argument("--runner-config", required=True)
    parser.add_argument("action", choices=("build", "ready", "test"))
    args = parser.parse_args(argv)
    try:
        orig = os.environ.get("STAND_EVENT_ORIGINAL_JOB_ID")
        cfg = role.config(args.stand_config, inputs=args.action == "build" and not orig)
        if cfg["target"] != os.environ["STAND_EVENT_TARGET"] or os.environ["STAND_EVENT_REPOSITORY"] != "demo":
            raise ValueError("event does not refer to this installation and demo source")
        sha = os.environ["STAND_EVENT_SHA"]
        if args.action == "build":
            if orig:
                build = "event-" + orig
                receipt = role.status(cfg, build)
                if not any(item["id"] == "app" and item["sha"] == sha for item in receipt["sources"]):
                    raise ValueError("retry source differs from the frozen snapshot")
                action = "retry" if receipt.get("attempts") else "start"
                return role.main(["--config", args.stand_config, "--build-id", build, action])
            return role.main(["--config", args.stand_config, "--build-id", "event-" + os.environ["STAND_EVENT_JOB_ID"],
                              "update", "--source-sha", sha, "--component", "app"])
        build = role.current(cfg)
        receipt = role.ready(cfg, build)
        if not any(item["id"] == "app" and item["sha"] == sha for item in receipt["sources"]):
            raise ValueError("ready build does not match the event source SHA")
        if args.action == "test":
            if runner.configure(args.runner_config)["role"] not in ("api", "web"):
                raise ValueError("only an API or Web functional runner is accepted by this hook")
            return runner.main(["--config", args.runner_config, "run", "--deployment",
                                str(role.build_dir(cfg, build) / "deployment.json")])
        return 0
    except (ValueError, OSError, KeyError, stand.StandError) as exc:
        print(f"event hook: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
