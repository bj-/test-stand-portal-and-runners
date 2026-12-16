"""Read-only local Docker inventory. No Docker socket is exposed to the portal."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from . import runtime, stand


def host_counters():
    """Return cumulative busy/total CPU ticks and physical memory used/total."""
    if sys.platform.startswith("linux"):
        with open("/proc/stat", encoding="ascii") as stream:
            ticks = [int(v) for v in stream.readline().split()[1:9]]
        with open("/proc/meminfo", encoding="ascii") as stream:
            mem = {k: int(v.split()[0]) * 1024 for k, v in (line.split(":") for line in stream)}
        total = sum(ticks)
        return total - ticks[3] - ticks[4], total, mem["MemTotal"] - mem["MemAvailable"], mem["MemTotal"]
    if os.name == "nt":
        import ctypes as ct
        idle, kernel, user = (ct.c_ulonglong() for _ in range(3))
        kernel32 = ct.windll.kernel32
        # MEMORYSTATUSEX starts with two DWORDs followed by seven DWORDLONGs.
        mem = (ct.c_ulonglong * 8)()
        mem[0] = ct.sizeof(mem)
        if not (kernel32.GetSystemTimes(ct.byref(idle), ct.byref(kernel), ct.byref(user))
                and kernel32.GlobalMemoryStatusEx(ct.byref(mem))):
            raise OSError("host counters unavailable")
        total = kernel.value + user.value
        return total - idle.value, total, mem[1] - mem[2], mem[1]
    return None


def bindings(config):
    root = config["work_root"]
    directory = runtime.safe_path(root, root / "stands", exists=False)
    if not directory.is_dir():
        return []
    result = []
    for path in directory.iterdir():
        if not stand.ID.fullmatch(path.name) or stand.is_link(path) or not path.is_dir():
            continue
        state = runtime.safe_path(root, path / "execution.json", exists=False)
        if not state.exists():
            continue
        identity = stand.read_json(runtime.safe_path(root, path / ".worker-identity.json"))
        data = stand.read_json(state)
        if (identity["stand"] != path.name or identity.get("target_host", config["host_id"]) != config["host_id"]
                or Path(data["workspace"]) != path or not re.fullmatch(r"stand-[0-9a-f]{32}", data["project_name"])):
            raise ValueError("invalid workspace identity")
        # Historical execution files predate build IDs. The portal knows its own build history.
        result.append({"stand_id": path.name, "compose_project": data["project_name"], "build_id": None})
    return result


def docker(*args):
    completed = subprocess.run(["docker", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               stdin=subprocess.DEVNULL, timeout=15, check=True, encoding="utf-8",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return completed.stdout.strip()


def local_root():
    endpoint = os.environ.get("DOCKER_HOST") if not os.environ.get("DOCKER_CONTEXT") else None
    if not endpoint:
        endpoint = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not endpoint.startswith(("unix:///", "npipe:////./pipe/")):
        raise ValueError("local Docker required")
    return docker("info", "--format", "{{.DockerRootDir}}")


# Project only the fields needed for correlation. In particular, do not collect env,
# command lines, health logs, file paths, application labels, or registry credentials.
_PROJECT = '{{with (index . "Labels")}}{{json (index . "com.docker.compose.project")}}{{else}}null{{end}}'
_CONFIG_PROJECT = '{{with (index . "Config")}}' + _PROJECT + '{{else}}null{{end}}'
_SERVICE = _CONFIG_PROJECT.replace(".project", ".service")
_FORMATS = {
    "container": ('[{{json .Id}},{{json .Name}},' + _CONFIG_PROJECT + ',' + _SERVICE +
                  ',{{json .State.Status}},{{with (index .State "Health")}}{{json .Status}}{{else}}null{{end}},'
                  '{{json .Config.Image}},{{json .Image}},'
                  '[{{range .Mounts}}{{if eq .Type "volume"}}{{json .Name}},{{end}}{{end}}null],'
                  '[{{range .NetworkSettings.Networks}}{{json (index . "NetworkID")}},{{end}}null]]'),
    "image": '[{{json .Id}},{{json .RepoTags}},' + _CONFIG_PROJECT + ',' + _SERVICE + ',{{json .Size}}]',
    "volume": '[{{json .Name}},' + _PROJECT + ']',
    "network": '[{{json .Id}},{{json .Name}},' + _PROJECT + ',{{len .Containers}}]',
}


def inspect_rows(kind):
    args = ["--quiet"]
    if kind != "volume":
        args.append("--no-trunc")
    if kind in ("container", "image"):
        args.append("--all")
    ids = list(dict.fromkeys(docker(kind, "ls", *args).splitlines()))
    if len(ids) > 10000 or any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9:_.-]{0,254}", i) for i in ids):
        raise ValueError("invalid resource list")
    for offset in range(0, len(ids), 80):
        batch = ids[offset:offset + 80]
        lines = docker(kind, "inspect", "--format", _FORMATS[kind], *batch).splitlines()
        if len(lines) != len(batch):
            raise ValueError("incomplete inspection")
        for line in lines:
            yield json.loads(line)


def bytes_value(text):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kMGTPE]?)(i?)B", text.strip(), flags=re.I)
    if not match:
        return None
    power = " KMGTPE".index(match[2].upper() or " ")
    return int(float(match[1]) * (1024 if match[3] else 1000) ** power)


def container_stats():
    values = {}
    try:
        for line in docker("stats", "--no-stream", "--no-trunc", "--format",
                           "{{.ID}} {{.CPUPerc}} {{.MemUsage}}").splitlines():
            ident, cpu, memory = line.split(maxsplit=2)
            values[ident] = (float(cpu.rstrip("%")), bytes_value(memory.partition("/")[0]))
    except (ValueError, OSError, subprocess.SubprocessError):
        pass  # Optional, e.g. stats not supported by this engine.
    return values


def volume_sizes():
    sizes = {}
    try:
        for line in docker("system", "df", "-v", "--format",
                           "{{range .Volumes}}{{println .Name .Size}}{{end}}").splitlines():
            name, size = line.split(maxsplit=1)
            sizes[name] = bytes_value(size)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return sizes


def build_cache_usage():
    """Docker's summary accounts for shared layers. Never add individual records."""
    try:
        rows = docker("system", "df", "--format", "{{json .}}")
        for line in rows.splitlines():
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("Type") != "Build Cache":
                continue
            total = bytes_value(str(row.get("Size", "")))
            # Some CLI versions append a percentage in parentheses.
            reclaimable = bytes_value(str(row.get("Reclaimable", "")).partition("(")[0])
            if total is None or (reclaimable is not None and reclaimable > total):
                return {}
            return dict(build_cache_bytes=total, build_cache_reclaimable_bytes=reclaimable,
                        build_cache_observed_at=runtime.now())
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return {}


def inventory(sizes):
    stats = container_stats()
    resources = []
    volumes, networks, images = set(), set(), set()
    for ident, name, project, service, state, health, image, image_id, mounts, connected in inspect_rows("container"):
        volumes.update(mounts)
        networks.update(connected)
        images.add(image_id)
        cpu, memory = stats.get(ident, (None, None))
        resources.append(dict(kind="container", id=ident, name=name.lstrip("/"), compose_project=project or None,
                              service=service or None, state=state, health=health, image=image, size_bytes=None,
                              in_use=state in ("running", "paused", "restarting"), cpu_percent=cpu, memory_used_bytes=memory))
    for ident, tags, project, service, size in inspect_rows("image"):
        resources.append(dict(kind="image", id=ident, name=tags[0] if tags else ident, compose_project=project or None,
                              service=service or None, size_bytes=size, in_use=ident in images))
    for ident, name, project, count in inspect_rows("network"):
        resources.append(dict(kind="network", id=ident, name=name, compose_project=project or None,
                              size_bytes=None, in_use=bool(count) or ident in networks))
    for name, project in inspect_rows("volume"):
        resources.append(dict(kind="volume", id=name, name=name, compose_project=project or None,
                              size_bytes=sizes.get(name), in_use=name in volumes))
    for item in resources:
        for field in ("service", "state", "health", "image"):
            item.setdefault(field, None)
    return resources


def collect(config, cache=None):
    # Compare lifecycle confirmations to the start of the scan. A deletion can
    # finish while the engine is still returning resources from an earlier list.
    sample = dict(host_id=config["host_id"], version="0.2.0", observed_at=runtime.now(), complete=False, resources=[], bindings=[], cpu_percent=None,
                  memory_used_bytes=None, memory_total_bytes=None, disk_free_bytes=None, disk_total_bytes=None)
    try:
        before = host_counters()
    except (OSError, KeyError, ValueError):
        before = None
    try:
        root = local_root()
        disk = config.get("monitor_disk_path") or (root if sys.platform.startswith("linux") else None)
        if disk:
            try:
                usage = shutil.disk_usage(disk)
                sample.update(disk_free_bytes=usage.free, disk_total_bytes=usage.total)
            except OSError:
                pass
        if cache is None:
            cache = {}
        if time.monotonic() >= cache.get("expires", 0):
            # Disk accounting can be slow. Refresh independently of the inventory
            # cadence. If it fails, the portal retains the last dated measurement.
            cache.update(sizes=volume_sizes(), build_cache=build_cache_usage(), expires=time.monotonic() + 300)
        sample.update(cache.get("build_cache", {}))
        resources = inventory(cache["sizes"])
        owners = bindings(config)
        if len(resources) <= 10000 and len(owners) <= 2000:
            sample.update(complete=True, bindings=owners, resources=resources)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"monitor: incomplete Docker inventory ({type(exc).__name__})", file=sys.stderr, flush=True)
    if before:
        try:
            busy, total, used, capacity = host_counters()
            sample.update(memory_used_bytes=used, memory_total_bytes=capacity)
            if total > before[1]:
                sample["cpu_percent"] = round(max(0, min(100, 100 * (busy - before[0]) / (total - before[1]))), 2)
        except (OSError, ValueError, KeyError):
            pass
    if len(stand.canonical(sample)) > 4 * 1024 * 1024:
        sample.update(complete=False, bindings=[], resources=[])
    return sample


def publish(config, api, cache=None, stop=None):
    sample = collect(config, cache)
    if stop and stop.is_set():
        return False
    api.request("POST", "infrastructure", sample)
    return sample["complete"]


def publish_loop(config, api, stop):
    cache = {}
    while not stop.is_set():
        started = time.monotonic()
        try:
            publish(config, api, cache, stop)
        except Exception as exc:
            # Inventory is independent of all leases, including long builds.
            print(f"monitor: snapshot not delivered ({type(exc).__name__})", file=sys.stderr, flush=True)
        stop.wait(max(1, 30 - (time.monotonic() - started)))
