#!/usr/bin/env python3
"""Install the standalone Linux host updater without deploying the portal."""
import argparse
import ast
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from host_config import HostConfig, trusted

HERE = Path(__file__).resolve().parent
DEFAULT_REPOSITORY = 'https://github.com/bj-/test-stand-portal-and-runners.git'


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument('--profile', choices=('main', 'demo'), required=True)
    result.add_argument('--wrapper', required=True, help='Root-owned executable accepting updater-compose')
    result.add_argument('--site-config', help='External site JSON forwarded as TEST_STANDS_SITE')
    result.add_argument('--legacy-code', default='/opt/test-portal')
    result.add_argument('--install-dir', default='/opt/test-portal-updater')
    result.add_argument('--config', default='/etc/test-portal-updater.json')
    result.add_argument('--host-config', default='/etc/test-portal-updater/host.json')
    result.add_argument('--environment-file', default='/etc/test-portal-updater.env')
    result.add_argument('--state-dir', default='/srv/data/portal/updates')
    result.add_argument('--work-dir', default='/srv/data/portal/updater')
    result.add_argument('--backups-dir', default='/srv/data/portal/backups/updates')
    result.add_argument('--repository', default=DEFAULT_REPOSITORY)
    result.add_argument('--ref', default='refs/heads/release')
    result.add_argument('--development-ref', help='Optional full branch ref for the development channel')
    result.add_argument('--unit', default='portal-updater.service')
    result.add_argument('--after-unit', action='append', default=[])
    result.add_argument('--agent-unit', action='append', default=None)
    result.add_argument('--health-url', default='http://127.0.0.1:8080/api/health')
    result.add_argument('--initial-image')
    result.add_argument('--runner-image', default='test-portal-runner')
    result.add_argument('--base-registry', default='docker.io/library')
    result.add_argument('--start', action='store_true', help='Restart only the updater after installation')
    result.add_argument('--plan', action='store_true', help='Print desired JSON and service without writes')
    return result


def service_path(path):
    # systemd syntax has quoting and specifier expansion of its own.
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', str(path)) or '..' in Path(path).parts:
        raise ValueError('Service paths must be absolute without spaces or systemd specifiers')
    return str(path)


def desired(args):
    url = urlsplit(args.repository)
    if (url.scheme not in ('https', 'ssh') or not url.hostname or url.password
            or (url.scheme == 'https' and url.username) or url.query or url.fragment
            or any(c in args.repository for c in '\r\n\0')):
        raise ValueError('Use a secret-free https:// or ssh:// repository URL')
    if not re.fullmatch(r'refs/(heads|tags)/[A-Za-z0-9_./-]+', args.ref):
        raise ValueError('A full branch or tag ref is required')
    if args.development_ref is not None and (
            not re.fullmatch(r'refs/heads/[A-Za-z0-9_./-]{1,200}', args.development_ref) or
            args.development_ref == args.ref):
        raise ValueError('A different full development branch ref is required')
    for unit in (args.unit, *args.after_unit):
        if not re.fullmatch(r'[A-Za-z0-9_.@:-]+\.service', unit):
            raise ValueError('Invalid service unit')
    for name in ('install_dir', 'config', 'host_config', 'environment_file', 'state_dir', 'work_dir', 'backups_dir'):
        service_path(getattr(args, name))
    agents = args.agent_unit if args.agent_unit is not None else (
        ['portal-agent.service', 'portal-agent-stands.service', 'portal-agent-appium.service']
        if args.profile == 'main' else ['demo-portal-agent.service'])
    host = dict(profile=args.profile, wrapper=args.wrapper, work_dir=args.work_dir,
                backups_dir=args.backups_dir, legacy_code=args.legacy_code,
                worker_path=str(Path(args.install_dir) / 'run.py'), agent_units=agents,
                health_url=args.health_url, initial_image=args.initial_image or (
                    'test-portal-portal' if args.profile == 'main' else 'demo/test-portal:local'),
                runner_image=args.runner_image, base_registry=args.base_registry)
    if args.site_config:
        host['site_config'] = args.site_config
    settings = HostConfig(host)
    settings.validate_layout(args.state_dir)
    for path in (args.config, args.host_config, args.environment_file, args.install_dir):
        state = Path(args.state_dir)
        if Path(path) == state or state in Path(path).parents:
            raise ValueError('Trusted configuration must be outside the shared queue')
    if args.site_config:
        state = Path(args.state_dir)
        site = Path(args.site_config)
        if site == state or state in site.parents:
            raise ValueError('Site configuration must be outside the shared queue')
    if len({args.config, args.host_config, args.environment_file}) != 3:
        raise ValueError('Configuration and environment files must be distinct')
    executables = {Path(args.install_dir) / name for name in ('run.py', 'adapter.py', 'host_config.py')}
    if any(Path(value) in executables for value in (args.config, args.host_config, args.environment_file)):
        raise ValueError('Configuration must not replace an installed executable')
    worker = dict(repository=args.repository, ref=args.ref, state_dir=args.state_dir,
                  work_dir=args.work_dir,
                  adapter=[str(Path(args.install_dir) / 'adapter.py'), '--config', args.host_config],
                  interval_seconds=3600, auto_apply=True, git_timeout_seconds=60,
                  drain_timeout_seconds=1800, command_timeout_seconds=300,
                  prepare_timeout_seconds=1800, poll_seconds=3)
    if args.development_ref is not None:
        worker['development_ref'] = args.development_ref
    after = ' '.join(['docker.service', 'network-online.target', *args.after_unit])
    service = f'''[Unit]
Description=Test Portal automatic source updater
After={after}
Wants=network-online.target
Requires=docker.service

[Service]
Type=simple
User=root
UMask=0022
Environment=GIT_TERMINAL_PROMPT=0
Environment=GCM_INTERACTIVE=never
EnvironmentFile=-{args.environment_file}
ExecStart=/usr/bin/python3 {args.install_dir}/run.py --config {args.config}
Restart=on-failure
RestartSec=15
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
'''
    return host, worker, service


def compatible(path, expected):
    """Keep all existing settings, including scheduling and private credentials."""
    if not path.exists():
        return
    old = json.loads(path.read_text(encoding='utf-8'))
    if any(old.get(key) != value for key, value in expected.items()):
        raise ValueError(f'Existing configuration differs; review and migrate explicitly: {path}')


def preflight(args, host, worker):
    if sys.platform != 'linux' or os.geteuid() != 0:
        raise ValueError('Install on Linux as root; --plan performs no installation')
    if sys.version_info < (3, 11):
        raise ValueError('Python 3.11 or newer is required')
    for tool in ('docker', 'python3', 'systemctl', 'git', 'curl', 'bash'):
        if shutil.which(tool) is None:
            raise ValueError(f'Missing host tool: {tool}')
    for name in ('run.py', 'host-adapter.py', 'host_config.py'):
        ast.parse((HERE / name).read_text(encoding='utf-8'))
    # Check every existing destination and parent before making any mutation.
    targets = [Path(getattr(args, name)) for name in
               ('install_dir', 'config', 'host_config', 'environment_file', 'work_dir', 'backups_dir', 'state_dir')]
    targets += [Path(args.install_dir) / name for name in ('run.py', 'adapter.py', 'host_config.py')]
    targets += [Path(args.work_dir) / 'operations', Path(args.work_dir) / 'releases',
                Path('/etc/systemd/system') / args.unit,
                Path('/etc/systemd/system') / (args.unit + '.d')]
    for target in targets:
        for candidate in (target, *target.parents):
            if candidate.exists() or candidate.is_symlink():
                trusted(candidate)
    trusted(Path(args.wrapper))
    if not Path(args.wrapper).is_file() or not os.access(args.wrapper, os.X_OK):
        raise ValueError('Host wrapper must be an executable file')
    if not Path(args.legacy_code).is_dir():
        raise ValueError('Legacy code directory is missing')
    trusted(Path(args.legacy_code), directory=True)
    if args.site_config:
        trusted(Path(args.site_config))
    compatible(Path(args.host_config), host)
    # Existing non-structural worker settings are deliberately retained.
    compatible(Path(args.config), {key: worker[key] for key in
               ('repository', 'ref', 'development_ref', 'state_dir', 'work_dir', 'adapter') if key in worker})
    active = subprocess.run(['systemctl', 'is-active', '--quiet', args.unit], check=False)
    if active.returncode == 0:
        raise ValueError('Stop the updater service before replacing its executable files')


def write(path, content, mode):
    fd, temporary = tempfile.mkstemp(prefix='.updater-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as output:
            os.fchmod(output.fileno(), mode)
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def install(args, host, worker, service):
    preflight(args, host, worker)
    directories = [(Path(args.install_dir), 0o755), (Path(args.work_dir), 0o755),
                   (Path(args.work_dir) / 'releases', 0o755),
                   (Path(args.work_dir) / 'operations', 0o700), (Path(args.backups_dir), 0o700),
                   (Path(args.state_dir), 0o755), (Path(args.host_config).parent, 0o700)]
    directories += [(Path(args.config).parent, 0o700), (Path(args.environment_file).parent, 0o700)]
    for path, mode in directories:
        existed = path.exists()
        path.mkdir(parents=True, exist_ok=True, mode=mode)
        if not existed:
            path.chmod(mode)
    for source, target in (('run.py', 'run.py'), ('host-adapter.py', 'adapter.py'), ('host_config.py', 'host_config.py')):
        write(Path(args.install_dir) / target, (HERE / source).read_text(encoding='utf-8'), 0o755)
    for path, value in ((Path(args.host_config), host), (Path(args.config), worker)):
        if not path.exists():
            write(path, json.dumps(value, indent=2) + '\n', 0o600)
    environment = Path(args.environment_file)
    if not environment.exists():
        write(environment, '', 0o600)
    write(Path('/etc/systemd/system') / args.unit, service, 0o644)
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', 'enable', args.unit], check=True)
    if args.start:
        subprocess.run(['systemctl', 'restart', args.unit], check=True)


def main():
    args = parser().parse_args()
    try:
        host, worker, service = desired(args)
        if args.plan:
            print(json.dumps(dict(host=host, worker=worker, service=service), indent=2))
        else:
            install(args, host, worker, service)
            print('Updater installed and enabled. Review the host configuration before starting the service.')
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # These errors contain host paths or fixed preflight messages, never tool output.
        print(f'Updater installation refused or failed: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
