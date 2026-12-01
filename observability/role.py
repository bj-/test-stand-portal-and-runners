"""Independent observability lifecycle. Python standard library + Docker Compose."""
from __future__ import annotations

import argparse
import base64
import os
from pathlib import Path
import secrets
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parent


def read_env(path: Path) -> dict[str, str]:
    values = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def compose(env_file: Path, values: dict[str, str]) -> list[str]:
    command = ["docker", "compose", "--project-directory", str(ROOT),
               "--env-file", str(env_file), "-f", str(ROOT / "compose.yaml")]
    if values.get("OBS_SHARED_NETWORK"):
        command += ["-f", str(ROOT / "compose.shared.yaml")]
    if values.get("OBS_EXPOSE_PROMETHEUS") == "1":
        command += ["-f", str(ROOT / "compose.prometheus.yaml")]
    return command


def health(values: dict[str, str]) -> None:
    address = values.get("OBS_BIND_ADDRESS", "127.0.0.1")
    if address == "0.0.0.0":
        address = "127.0.0.1"
    grafana = f"http://{address}:{values.get('OBS_GRAFANA_PORT', '3000')}"
    user = values.get("OBS_ADMIN_USER", "admin")
    token = base64.b64encode(f"{user}:{values['OBS_ADMIN_PASSWORD']}".encode()).decode()
    paths = [grafana + "/api/health",
             grafana + "/api/datasources/proxy/uid/prometheus/-/ready",
             grafana + "/api/datasources/proxy/uid/loki/ready",
             f"http://{address}:{values.get('OBS_ALLOY_PORT', '12345')}/-/ready"]
    for url in paths:
        headers = {"Authorization": "Basic " + token} if url.startswith(grafana + "/") else {}
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as response:
            if response.status != 200:
                raise RuntimeError(f"Not ready: {url}")
        print(f"ready: {url}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", required=True, type=Path,
                        help="Installation env outside the source checkout")
    parser.add_argument("command", choices=["install", "check", "start", "update", "health", "logs", "stop"])
    parser.add_argument("--stand-target", help="Optional host:port serving /metrics (install only)")
    args = parser.parse_args(argv)
    env_file = args.env_file.resolve()
    if args.stand_target is not None and args.command != "install":
        parser.error("--stand-target is accepted only with install; otherwise edit installation env")
    if args.stand_target and any(char in args.stand_target for char in "\r\n/#= "):
        parser.error("--stand-target must be host:port, without a URL scheme or path")
    if args.command == "install" and not env_file.exists():
        env_file.parent.mkdir(parents=True, exist_ok=True)
        env_file.write_text(
            "OBS_PROJECT_NAME=stand-observability\nOBS_ENVIRONMENT=dev\n"
            "OBS_BIND_ADDRESS=127.0.0.1\nOBS_GRAFANA_PORT=3000\n"
            "OBS_OTLP_PORT=4318\nOBS_INFLUX_PORT=8086\nOBS_LOGS_PORT=3500\n"
            "OBS_ALLOY_PORT=12345\nOBS_ADMIN_USER=admin\n"
            f"OBS_ADMIN_PASSWORD={secrets.token_urlsafe(32)}\n"
            f"STAND_METRICS_TARGET={args.stand_target or ''}\n"
            "OBS_METRICS_RETENTION=7d\nOBS_METRICS_SIZE=2GB\n"
            "OBS_LOG_RETENTION=168h\nOBS_LOG_RATE_MB=4\n",
            encoding="utf-8")
        if os.name != "nt":
            env_file.chmod(0o600)
    if not env_file.exists():
        parser.error("Installation env does not exist; use install or copy env.example first")
    values = read_env(env_file)
    # One effective environment for Compose interpolation, overrides and health URLs.
    values.update({key: value for key, value in os.environ.items()
                   if key.startswith("OBS_") or key == "STAND_METRICS_TARGET"})
    if not values.get("OBS_ADMIN_PASSWORD"):
        parser.error("OBS_ADMIN_PASSWORD must be nonempty")
    if args.command == "health":
        health(values)
        return 0
    command = compose(env_file, values)
    child_env = {**os.environ, **values}
    if args.command == "check":
        subprocess.run(command + ["config", "--quiet"], env=child_env, check=True)
    elif args.command == "install":
        subprocess.run(command + ["config", "--quiet"], env=child_env, check=True)
        subprocess.run(command + ["pull"], env=child_env, check=True)
        print(f"Installed configuration: {env_file}. Start explicitly with start.")
    elif args.command in {"start", "update"}:
        if args.command == "update":
            subprocess.run(command + ["pull"], env=child_env, check=True)
        subprocess.run(command + ["up", "-d"], env=child_env, check=True)
    elif args.command == "logs":
        subprocess.run(command + ["logs", "--tail", "200"], env=child_env, check=True)
    else:
        subprocess.run(command + ["stop"], env=child_env, check=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"observability: {error}", file=sys.stderr)
        sys.exit(1)
