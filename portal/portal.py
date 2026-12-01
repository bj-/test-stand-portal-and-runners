#!/usr/bin/env python3
"""Independent portal lifecycle using a supplied test-portal checkout."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
import portal_local


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Parse the command rather than replacing argument values (paths may contain
    # command names). Keep the established launcher options and user commands.
    parser = portal_local.parser()
    for action, target in (("install", "init"), ("check", "doctor"),
                           ("start", "up"), ("stop", "down"), ("update", "up")):
        parser._subparsers._group_actions[0].choices[action] = parser._subparsers._group_actions[0].choices[target]
    args = parser.parse_args(argv)
    aliases = {"install": "init", "check": "doctor", "start": "up", "stop": "down", "update": "up"}
    command = args.command
    # Locate command after the global options; option values are never changed.
    index = 0
    while argv[index].startswith("--"):
        index += 1 if "=" in argv[index] else 2
    argv[index] = aliases.get(command, command)
    if argv[index] == "init":
        argv.append("--portal-only")
    return portal_local.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
