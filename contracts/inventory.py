"""Validate a private role-to-host inventory without deploying anything."""
import argparse
import sys

from contracts import common
from stands import stand

ROLES = {"portal", "docker-stand", "stand-worker", "runner-api", "runner-web", "runner-mobile",
         "runner-load", "event-agent", "observability"}


def validate(directory, value):
    common.keys(value, ("schema_version", "hosts", "roles", "environments"), ("secret_refs",))
    stand.version(value["schema_version"], "inventory")
    hosts, roles, envs = (value[key] for key in ("hosts", "roles", "environments"))
    if not isinstance(hosts, dict) or not hosts or not isinstance(roles, dict) or not roles or not isinstance(envs, dict) or not envs:
        raise ValueError("nonempty hosts, roles and environments mappings required")
    for name, host in hosts.items():
        common.identifier(name, "host id")
        common.keys(host, ("address",), ("description",))
        if not isinstance(host["address"], str) or not host["address"] or any(c.isspace() for c in host["address"]):
            raise ValueError("explicit host address required")
    for name, role in roles.items():
        common.identifier(name, "role id")
        common.keys(role, ("type", "host"), ("config",))
        if role["type"] not in ROLES or role["host"] not in hosts:
            raise ValueError("unknown role type or host")
        if "config" in role and not common.local_path(role["config"], directory).is_file():
            raise ValueError("role config file does not exist")
    for name, environment in envs.items():
        if name not in {"dev", "test", "stage"}:
            raise ValueError("unknown environment")
        common.keys(environment, ("stand", "runners"))
        if environment["stand"] not in roles or roles[environment["stand"]]["type"] != "docker-stand":
            raise ValueError("environment must select a Docker stand")
        if not isinstance(environment["runners"], list) or any(item not in roles or not roles[item]["type"].startswith("runner-") for item in environment["runners"]):
            raise ValueError("environment must select registered runners")
    for name, ref in value.get("secret_refs", {}).items():
        common.identifier(name, "secret reference id")
        if not isinstance(ref, str) or not ref.startswith(("file:", "env:")) or not ref.partition(":")[2]:
            raise ValueError("store file or environment references, not secrets")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory")
    args = parser.parse_args(argv)
    try:
        directory, value = common.read_config(args.inventory)
        validate(directory, value)
        print("Inventory valid (no connections or deployments made).")
        return 0
    except (ValueError, OSError, TypeError, AttributeError, stand.StandError) as exc:
        print(f"inventory: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
