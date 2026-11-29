#!/usr/bin/env python3
"""Run public deployment tools against a trusted, external installation manifest."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


PACKAGE = Path(__file__).resolve().parents[2]
IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}\Z")
VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class SiteError(ValueError):
    pass


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise SiteError("invalid installation identifier")
    return value


def object_value(value, field):
    if not isinstance(value, dict):
        raise SiteError(f"{field} must be an object")
    return value


def string_list(value, field):
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise SiteError(f"{field} must be a list of non-empty strings")
    return value


def location(root, value, *, label="path", optional=False):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise SiteError(f"invalid {label}")
    path = Path(value)
    resolved = (root / path).resolve() if not path.is_absolute() else path.resolve()
    if not path.is_absolute() and not resolved.is_relative_to(root):
        raise SiteError(f"{label} leaves its configured root")
    if not optional and not resolved.is_file():
        raise SiteError(f"missing {label}: {resolved}")
    return resolved


def variables(path, *, shell_literals=False):
    """Read KEY=value without performing shell expansion or executing the file."""
    values = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not VARIABLE.fullmatch(key):
            raise SiteError(f"invalid assignment at line {number} in {path.name}")
        value = value.strip()
        if shell_literals:
            tokens = shlex.split(value, comments=True)
            if len(tokens) > 1:
                raise SiteError(f"invalid value at line {number} in {path.name}")
            value = tokens[0] if tokens else ""
        elif value[:1] in ("'", '"'):
            tokens = shlex.split(value, comments=True)
            if len(tokens) != 1:
                raise SiteError(f"invalid value at line {number} in {path.name}")
            value = tokens[0]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
        values[key] = value
    return values


def literal_env(value, field):
    result = object_value(value, field)
    if any(not VARIABLE.fullmatch(k) or not isinstance(v, str) or "\x00" in v for k, v in result.items()):
        raise SiteError(f"{field} must contain environment names and literal strings")
    return result


class Installation:
    def __init__(self, manifest):
        manifest = Path(manifest).resolve(strict=True)
        if manifest.is_relative_to(PACKAGE):
            raise SiteError("the installation manifest must be outside the package")
        self.root = manifest.parent
        self.spec = object_value(json.loads(manifest.read_text(encoding="utf-8-sig")), "manifest")
        if self.spec.get("version") != 1:
            raise SiteError("unsupported installation manifest version")
        self.targets = object_value(self.spec.get("targets"), "targets")

    def profile(self, name):
        name = identifier(name)
        if name not in self.targets:
            raise SiteError(f"unknown installation target: {name}")
        return object_value(self.targets[name], name)

    def site_file(self, value, label="path", optional=False):
        return location(self.root, value, label=label, optional=optional)

    def active(self, profile, environ):
        pointer = profile.get("active_release")
        current = self.site_file(pointer, "active release", optional=True) if pointer else None
        values = variables(current, shell_literals=True) if current and current.exists() else {}
        # The updater selects a candidate for prepare/activate. Reading the
        # pointer alone must continue to select the active application.
        code = environ.get("PORTAL_UPDATER_CODE") or values.get("PORTAL_CODE") or profile.get("platform_code")
        platform = self.site_file(code, "platform code", optional=True) if code else PACKAGE
        image = environ.get("PORTAL_UPDATER_IMAGE") or values.get("PORTAL_IMAGE")
        return platform, image

    def compose(self, name, args, environ=None):
        profile = self.profile(name)
        inherited = dict(os.environ if environ is None else environ)
        platform, image = self.active(profile, inherited) if profile.get("portal") is True else (PACKAGE, None)
        env = dict(inherited, **literal_env(profile.get("environment", {}), "environment"))
        paths = object_value(profile.get("paths", {}), "paths")
        for key, value in paths.items():
            if not VARIABLE.fullmatch(key):
                raise SiteError("invalid environment path name")
            env[key] = str(self.site_file(value, key, optional=True))
        if profile.get("portal") is True:
            env["PORTAL_CODE"] = str(platform)
            if image:
                env["PORTAL_IMAGE"] = image
        if "TEST_STANDS_CONFIG_ROOT" not in env:
            env["TEST_STANDS_CONFIG_ROOT"] = str(self.root)
        work = profile.get("project_directory", ".")
        work = platform if work == "@platform" else self.site_file(work, "project directory", optional=True)
        if not work.is_dir():
            raise SiteError(f"missing project directory: {work}")
        project = identifier(profile.get("project", name))
        command = ["docker", "compose", "--project-name", project, "--project-directory", str(work)]
        for raw in string_list(profile.get("env_files", []), "env_files"):
            command.extend(["--env-file", str(self.site_file(raw, "environment file"))])
        files = string_list(profile.get("compose_files", []), "compose_files")
        if not files:
            raise SiteError("compose_files must not be empty")
        for raw in files:
            if raw.startswith("@platform/"):
                rel = raw.removeprefix("@platform/")
                if Path(rel).is_absolute():
                    raise SiteError("invalid platform Compose file")
                path = location(platform, rel, label="platform Compose file")
            else:
                path = self.site_file(raw, "site Compose file")
            command.extend(["-f", str(path)])
        for raw in string_list(profile.get("optional_compose_files", []), "optional_compose_files"):
            path = self.site_file(raw, "optional Compose file", optional=True)
            if path.is_file():
                command.extend(["-f", str(path)])
        return [*command, *args], env

    def agent(self, name, role, environ=None):
        profile = self.profile(name)
        if profile.get("portal") is not True:
            raise SiteError("agents require a portal target")
        specs = object_value(profile.get("agents", {}), "agents")
        role = identifier(role)
        if role not in specs:
            raise SiteError(f"unknown agent: {role}")
        spec = object_value(specs[role], "agent")
        env = dict(os.environ if environ is None else environ)
        platform, _ = self.active(profile, env)
        env.update(literal_env(profile.get("environment", {}), "environment"))
        for raw in string_list(spec.get("env_files", []), "agent env_files"):
            env.update(variables(self.site_file(raw, "agent environment file")))
        env.update(literal_env(spec.get("environment", {}), "agent environment"))
        for key, raw in object_value(spec.get("paths", {}), "agent paths").items():
            if not VARIABLE.fullmatch(key):
                raise SiteError("invalid agent path name")
            env[key] = str(self.site_file(raw, "agent path", optional=True))
        for key, source in literal_env(spec.get("from_env", {}), "agent from_env").items():
            if not env.get(source):
                raise SiteError(f"missing environment value for agent: {source}")
            env[key] = env[source]
        prefix = [str(self.site_file(raw, "agent PATH entry", optional=True))
                  for raw in string_list(spec.get("path_prefix", []), "path_prefix")]
        if prefix:
            env["PATH"] = os.pathsep.join([*prefix, env.get("PATH", "")])
        script = location(platform, "agent/agent.py", label="agent code")
        return [sys.executable, str(script)], env

    def action(self, name, action, environ=None):
        profile = self.profile(name)
        actions = object_value(profile.get("actions", {}), "actions")
        action = identifier(action)
        if action not in actions:
            raise SiteError(f"unknown installation action: {action}")
        spec = object_value(actions[action], "action")
        env = dict(os.environ if environ is None else environ)
        release = {**profile, **{key: spec[key] for key in ("platform_code", "active_release") if key in spec}}
        platform, _ = self.active(release, env) if (profile.get("portal") is True or "active_release" in release) else (PACKAGE, None)
        env.update(literal_env(profile.get("environment", {}), "environment"))
        for raw in string_list(spec.get("env_files", []), "action env_files"):
            env.update(variables(self.site_file(raw, "action environment file")))
        env.update(literal_env(spec.get("environment", {}), "action environment"))
        prefix = [str(self.site_file(raw, "action PATH entry", optional=True))
                  for raw in string_list(spec.get("path_prefix", []), "path_prefix")]
        if prefix:
            env["PATH"] = os.pathsep.join([*prefix, env.get("PATH", "")])
        for key, source in literal_env(spec.get("from_env", {}), "action from_env").items():
            if not env.get(source):
                raise SiteError(f"missing environment value for action: {source}")
            env[key] = env[source]
        argv = string_list(spec.get("argv"), "action argv")
        if not argv:
            raise SiteError("action argv must not be empty")
        result = []
        for item in argv:
            if item.startswith("@platform/") or item.startswith("@site/"):
                kind, rel = item.split("/", 1)
                if Path(rel).is_absolute():
                    raise SiteError("action path must be relative")
                root = platform if kind == "@platform" else self.root
                result.append(str(location(root, rel, label="action path", optional=True)))
            else:
                result.append(item)
        return result, env

    def deploy(self, name):
        profile = self.profile(name)
        groups = object_value(profile.get("deploy"), "deploy")
        infra = [identifier(value) for value in string_list(groups.get("infrastructure", []), "infrastructure")]
        services = [identifier(value) for value in string_list(groups.get("services", []), "services")]
        migrate = groups.get("migration")
        steps = []
        if infra:
            steps.append(["up", "-d", *infra])
        if migrate:
            steps.append(["--profile", "migrate", "run", "--rm", identifier(migrate)])
        if services:
            steps.append(["up", "-d", *services])
        if not steps:
            raise SiteError("deploy has no operations")
        for step in steps:
            command, env = self.compose(name, step)
            subprocess.run(command, env=env, check=True)

    def sync_results(self, name, environ=None):
        profile = self.profile(name)
        manifest = profile.get("result_repositories")
        if not manifest:
            return
        config = self.site_file(manifest, "result repositories")
        root_value = object_value(profile.get("paths", {}), "paths").get("RESULTS_ROOT")
        root = self.site_file(root_value, "results directory", optional=True)
        env = dict(os.environ if environ is None else environ)
        # The host's standard Git credentials are used. Do not carry a password
        # in the repository manifest or command line.
        env["GIT_TERMINAL_PROMPT"] = "0"
        root.mkdir(parents=True, exist_ok=True)
        for line in config.read_text(encoding="utf-8-sig").splitlines():
            fields = shlex.split(line, comments=True)
            if not fields:
                continue
            if len(fields) not in (2, 3):
                raise SiteError("expected one result repository per line")
            alias, url = fields[:2]
            dest = location(root, identifier(alias), label="result checkout", optional=True)
            parsed = urlsplit(url)
            if parsed.scheme not in ("https", "ssh") or not parsed.hostname or parsed.password or (
                    parsed.scheme == "https" and parsed.username):
                raise SiteError("result URLs must be HTTPS or SSH without embedded credentials")
            if (dest / ".git").exists():
                command = ["git", "-C", str(dest), "pull", "--quiet", "--ff-only"]
            elif dest.exists():
                raise SiteError(f"result checkout already exists: {dest.name}")
            else:
                command = ["git", "clone", "--quiet"]
                if len(fields) == 3:
                    command.extend(["--branch", fields[2]])
                command.extend(["--", url, str(dest)])
            subprocess.run(command, env=env, check=True)

    def backup(self, name):
        profile = self.profile(name)
        cfg = object_value(profile.get("backup"), "backup")
        directory = self.site_file(cfg.get("directory"), "backup directory", optional=True)
        directory.mkdir(parents=True, exist_ok=True)
        command, env = self.compose(name, ["exec", "-T", identifier(cfg.get("service", "postgres")),
                                         "pg_dump", "-U", identifier(cfg.get("user", "portal")),
                                         "-d", identifier(cfg.get("database", "portal")), "-Fc"])
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        tmp = tempfile.NamedTemporaryFile(prefix=".dump-", dir=directory, delete=False)
        path = Path(tmp.name)
        try:
            with tmp:
                subprocess.run(command, env=env, stdout=tmp, check=True)
            if path.stat().st_size == 0:
                raise SiteError("empty PostgreSQL backup")
            target = directory / f"portal-{timestamp}.dump"
            path.replace(target)
            print(target)
        finally:
            path.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=os.environ.get("TEST_STANDS_SITE"))
    parser.add_argument("target")
    parser.add_argument("command", choices=("plan", "compose", "updater-compose", "updater-registry",
                                            "agent", "backup", "sync", "build", "info", "action", "deploy", "renew-tls"))
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if not args.config:
        parser.error("set --config or TEST_STANDS_SITE")
    trailing = args.args[1:] if args.args[:1] == ["--"] else args.args
    try:
        site = Installation(args.config)
        if args.command == "agent":
            if len(trailing) != 1:
                raise SiteError("specify one agent role")
            command, env = site.agent(args.target, trailing[0])
        elif args.command == "action":
            if len(trailing) != 1:
                raise SiteError("specify one installation action")
            command, env = site.action(args.target, trailing[0])
        elif args.command == "deploy":
            if trailing:
                raise SiteError("deploy takes no arguments")
            site.deploy(args.target)
            return 0
        elif args.command == "renew-tls":
            if trailing:
                raise SiteError("renew-tls takes no arguments")
            import tls
            print("renewed" if tls.renew(site, args.target) else "valid")
            return 0
        elif args.command in ("build", "info"):
            if trailing:
                raise SiteError(f"{args.command} takes no arguments")
            import stand_ops
            value = getattr(stand_ops, args.command)(site, args.target)
            print(json.dumps(value, ensure_ascii=False))
            return 0
        elif args.command == "backup":
            if trailing:
                raise SiteError("backup takes no arguments")
            site.backup(args.target)
            return 0
        elif args.command == "updater-registry":
            profile = site.profile(args.target)
            print(literal_env(profile.get("environment", {}), "environment").get("BASE_REGISTRY", "docker.io/library"))
            return 0
        else:
            if args.command == "sync":
                if trailing:
                    raise SiteError("sync takes no arguments")
                site.sync_results(args.target)
                trailing = ["exec", "-T", "portal", "python", "-m", "portal.cli", "sync"]
            command, env = site.compose(args.target, trailing)
        if args.command == "plan":
            # Environment values and dotenv contents are never included in the plan.
            print(json.dumps(command, ensure_ascii=False))
            return 0
        return subprocess.run(command, env=env).returncode
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"installation: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
