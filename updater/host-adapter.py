#!/usr/bin/env python3
"""Host adapter for updater/run.py; stdout is protocol JSON only.

This program is privileged. Its configuration and activation journal must never
be stored in PORTAL_UPDATE_DIR, which the web application can write.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from host_config import HostConfig

SHA = re.compile(r'^[0-9a-f]{40}$')


def sync_directory(path):
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def atomic(path, value, mode=0o600):
    """Persist both file contents and its directory entry before continuing."""
    fd, temporary = tempfile.mkstemp(prefix='.write-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            os.fchmod(output.fileno(), mode)
            output.write(value)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def atomic_json(path, value):
    atomic(path, json.dumps(value, sort_keys=True) + '\n')


def command(args, timeout=120, env=None, output=None, check=True, input_file=None):
    # Never include subprocess output, arguments, or environment in exceptions.
    process = subprocess.Popen([str(x) for x in args], stdin=input_file if input_file is not None else subprocess.DEVNULL,
                               stdout=output if output is not None else subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=env)
    try:
        stdout, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # Inherit the worker's process group so its outer deadline terminates
        # every nested bash/docker process. On our shorter deadline, stop each
        # process before discovering its children, preventing late host writes.
        stopped = []
        def stop_tree(pid):
            try:
                os.kill(pid, signal.SIGSTOP)
                stopped.append(pid)
                children = Path(f'/proc/{pid}/task/{pid}/children').read_text().split()
                for child in children:
                    stop_tree(int(child))
            except (ProcessLookupError, FileNotFoundError):
                pass
        stop_tree(process.pid)
        for pid in reversed(stopped):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait()
        raise RuntimeError('Host command timed out; inspect activation journal') from None
    if check and process.returncode:
        raise RuntimeError('Host command failed; inspect host service state')
    if not check:
        return process.returncode
    return (stdout or b'').decode('utf-8').strip()


class Adapter:
    def __init__(self, config):
        self.config = config
        self.profile = config.profile
        self.script = config.wrapper
        self.agents = config.agent_units
        self.work = config.work_dir
        self.backups = config.backups_dir
        self.journal = self.work / 'operations'

    def compose(self, *args, code=None, image=None, **kwargs):
        env = os.environ.copy()
        if self.config.site_config is not None:
            env['TEST_STANDS_SITE'] = str(self.config.site_config)
        if code is not None:
            env['PORTAL_UPDATER_CODE'] = str(code)
        if image is not None:
            env['PORTAL_UPDATER_IMAGE'] = image
        prefix = [self.script, 'updater-compose']
        return command([*prefix, *args], env=env, **kwargs)

    def container(self, name):
        result = self.compose('ps', '-q', name)
        if not re.fullmatch(r'[0-9a-f]{12,64}', result):
            raise RuntimeError('Required portal container is unavailable')
        return result

    def schema(self):
        value = command(['docker', 'exec', self.container('postgres'), 'psql', '-X',
                         '-v', 'ON_ERROR_STOP=1', '-U', 'portal', '-d', 'portal', '-Atc',
                         'SELECT version_num FROM alembic_version ORDER BY version_num'], timeout=30)
        rows = value.splitlines()
        if not rows or any(not re.fullmatch(r'[a-zA-Z0-9_]+', row) for row in rows):
            raise RuntimeError('Database migration revision is uncertain')
        return rows

    def control(self, operation):
        result = json.loads(self.compose('exec', '-T', 'portal', 'python', '-m',
                                         'portal.update_control', operation, timeout=30))
        if (not isinstance(result.get('running'), int) or isinstance(result['running'], bool)
                or result['running'] < 0 or not isinstance(result.get('maintenance'), bool)):
            raise RuntimeError('Invalid maintenance control response')
        return result

    def require_idle(self):
        result = self.control('idle')
        if result['running'] or result['maintenance'] is not True:
            raise RuntimeError('Portal is not drained')

    def current(self):
        selected = self.work / 'current.env'
        if selected.exists():
            values = dict(line.split('=', 1) for line in selected.read_text().splitlines()
                          if '=' in line and not line.startswith('#'))
            sha = shlex.split(values.get('PORTAL_REVISION', "''"))
            return {'revision': sha[0] if sha and SHA.fullmatch(sha[0]) else ''}
        value = command(['git', '-C', self.config.legacy_code, 'rev-parse', 'HEAD'], check=False)
        # The original install can be an archive without a .git directory.
        if value:
            return {'revision': ''}
        sha = command(['git', '-C', self.config.legacy_code, 'rev-parse', 'HEAD'])
        return {'revision': sha if SHA.fullmatch(sha) else ''}

    def source(self, source, sha):
        if not SHA.fullmatch(sha):
            raise RuntimeError('Invalid candidate revision')
        expected = self.work / 'releases' / sha
        if Path(source).resolve() != expected or not expected.is_dir() or expected.is_symlink():
            raise RuntimeError('Candidate must be an exported updater release')
        for name in ('Dockerfile', 'runner/Dockerfile', 'agent/agent.py', 'docker-compose.yaml'):
            if not (expected / name).is_file():
                raise RuntimeError('Candidate is missing required deployment files')
        if not (expected / 'updater/run.py').is_file():
            raise RuntimeError('Candidate updater entry point is missing')
        return expected

    def prepare(self, source, sha):
        source = self.source(source, sha)
        # Install releases readable by the host agent services.
        source.chmod(0o755)
        for path in source.rglob('*'):
            if path.is_symlink():
                raise RuntimeError('Release contains a symbolic link')
            path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
        self.compose('config', '--quiet', code=source, image=f'test-portal-update:{sha}')
        # The registry is a non-secret host setting. Never source the site env.
        registry = self.config.base_registry
        for image, context in ((f'test-portal-update:{sha}', source),
                               (f'test-portal-runner-update:{sha}', source / 'runner')):
            command(['docker', 'build', '--build-arg', f'BASE_REGISTRY={registry}',
                     '--label', f'org.opencontainers.image.revision={sha}', '-t', image, context], timeout=1700)
        heads = command(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'python',
                         f'test-portal-update:{sha}', '-c',
                         'from alembic.config import Config; from alembic.script import ScriptDirectory; '
                         'import json; print(json.dumps(sorted(ScriptDirectory.from_config(Config("alembic.ini")).get_heads())))'],
                        timeout=30)
        heads = json.loads(heads)
        if not heads or any(not isinstance(x, str) or not re.fullmatch(r'[a-zA-Z0-9_]+', x) for x in heads):
            raise RuntimeError('Candidate migration heads are uncertain')
        atomic_json(self.work / 'releases' / (sha + '.adapter.json'), {'revision': sha, 'heads': heads})
        return {'revision': sha}

    def operation(self):
        pointer = self.work / 'active.json'
        if not pointer.exists():
            return None
        active = json.loads(pointer.read_text())
        identifier = str(uuid.UUID(active['id']))
        value = json.loads((self.journal / (identifier + '.json')).read_text())
        if value['profile'] != self.profile:
            raise RuntimeError('Activation journal profile mismatch')
        return value

    def save(self, operation):
        atomic_json(self.journal / (operation['id'] + '.json'), operation)

    def select(self, code, image, revision):
        text = ''.join(f'{key}={shlex.quote(value)}\n' for key, value in (
            ('PORTAL_CODE', str(code)), ('PORTAL_IMAGE', image), ('PORTAL_REVISION', revision)))
        atomic(self.work / 'current.env', text, 0o644)

    def backup(self, identifier):
        identifier = str(uuid.UUID(identifier))
        self.require_idle()
        path = self.journal / (identifier + '.json')
        if path.exists():
            operation = json.loads(path.read_text())
            if operation['profile'] != self.profile or operation['phase'] not in ('backup_pending', 'backed_up'):
                raise RuntimeError('Backup operation cannot be reused')
        else:
            previous = self.operation()
            if previous and previous['phase'] not in ('complete', 'cancelled'):
                raise RuntimeError('Previous activation requires recovery')
            portal = self.container('portal')
            image = command(['docker', 'inspect', '--format', '{{.Image}}', portal])
            runner = command(['docker', 'image', 'inspect', '--format', '{{.Id}}', self.config.runner_image])
            active = [name for name in self.agents
                      if command(['systemctl', 'is-active', '--quiet', name], check=False) == 0]
            code = str(self.config.legacy_code)
            if (self.work / 'current.env').exists():
                code = command(['bash', '-c', '. "$1"; printf "%s" "$PORTAL_CODE"',
                                'updater-selection', self.work / 'current.env'])
            operation = dict(id=identifier, profile=self.profile, phase='backup_pending',
                             old_code=code, old_image=image, old_runner=runner,
                             old_revision=self.current()['revision'], old_schema=self.schema(),
                             active_agents=active, backup=str(self.backups / f'update-{identifier}.dump'))
            # Named backup tags retain the images even if routine pruning removes dangling images.
            command(['docker', 'tag', image, f'test-portal-backup:{identifier}'])
            command(['docker', 'tag', runner, f'test-portal-runner-backup:{identifier}'])
            self.save(operation)
        atomic_json(self.work / 'active.json', {'id': identifier})
        destination = Path(operation['backup'])
        if operation['phase'] == 'backed_up':
            if self.digest(destination) != operation['backup_sha256']:
                raise RuntimeError('Saved backup checksum mismatch')
            return {'backup': str(destination)}
        temporary = destination.with_suffix('.dump.part')
        with temporary.open('wb') as output:
            os.fchmod(output.fileno(), 0o600)
            command(['docker', 'exec', self.container('postgres'), 'pg_dump', '-U', 'portal',
                     '-d', 'portal', '-Fc'], timeout=180, output=output)
            output.flush()
            os.fsync(output.fileno())
        if self.schema() != operation['old_schema']:
            raise RuntimeError('Database revision changed during backup')
        # Validate the custom archive without restoring or modifying any database.
        with temporary.open('rb') as archive:
            command(['docker', 'exec', '-i', self.container('postgres'), 'pg_restore', '--list'],
                    timeout=60, input_file=archive)
        os.replace(temporary, destination)
        sync_directory(destination.parent)
        operation.update(phase='backed_up', backup_sha256=self.digest(destination))
        self.save(operation)
        return {'backup': str(destination)}

    @staticmethod
    def digest(path):
        with Path(path).open('rb') as data:
            return hashlib.file_digest(data, 'sha256').hexdigest()

    def activate(self, source, sha):
        source = self.source(source, sha)
        operation = self.operation()
        if not operation or operation['phase'] != 'backed_up':
            raise RuntimeError('A completed backup is required before activation')
        self.require_idle()
        if self.schema() != operation['old_schema'] or self.digest(operation['backup']) != operation['backup_sha256']:
            raise RuntimeError('Database or backup changed before activation')
        manifest = json.loads((self.work / 'releases' / (sha + '.adapter.json')).read_text())
        if manifest['revision'] != sha:
            raise RuntimeError('Candidate preparation metadata mismatch')
        operation.update(phase='activating', candidate=str(source), candidate_revision=sha,
                         candidate_schema=manifest['heads'], candidate_started=False)
        self.save(operation)
        for name in operation['active_agents']:
            command(['systemctl', 'stop', name], timeout=60)
        command(['docker', 'tag', f'test-portal-runner-update:{sha}', self.config.runner_image])
        self.select(source, f'test-portal-update:{sha}', sha)
        operation['candidate_started'] = True  # persist before compose can create a migrating container
        self.save(operation)
        self.compose('up', '-d', '--no-build', '--pull', 'never', '--no-deps', '--force-recreate', 'portal', timeout=180)
        operation['phase'] = 'verifying'
        self.save(operation)
        return {'revision': sha}

    def health(self):
        deadline = time.monotonic() + 90
        while True:
            if command(['curl', '--fail', '--silent', '--max-time', '2',
                        self.config.health_url], timeout=5, check=False) == 0:
                selection = self.work / 'current.env'
                expected = self.config.initial_image
                if selection.exists():
                    for line in selection.read_text().splitlines():
                        if line.startswith('PORTAL_IMAGE='):
                            expected = shlex.split(line.split('=', 1)[1])[0]
                actual = command(['docker', 'inspect', '--format', '{{.Image}}', self.container('portal')], timeout=5)
                expected_id = command(['docker', 'image', 'inspect', '--format', '{{.Id}}', expected], timeout=5)
                if actual != expected_id:
                    raise RuntimeError('Healthy endpoint belongs to an unexpected portal image')
                operation = self.operation()
                if operation and operation['phase'] in ('activating', 'verifying'):
                    if self.schema() != operation['candidate_schema']:
                        raise RuntimeError('Healthy portal has unexpected migration revision')
                    operation['phase'] = 'verified'
                    self.save(operation)
                return {'healthy': True}
            if time.monotonic() >= deadline:
                raise RuntimeError('Portal did not become healthy')
            time.sleep(2)

    def rollback(self):
        operation = self.operation()
        if not operation or operation['phase'] not in ('activating', 'verifying', 'verified', 'rolling_back', 'rolled_back'):
            raise RuntimeError('No recoverable activation journal')
        if operation['phase'] == 'rolled_back':
            return {'revision': operation['old_revision']}
        # Stop the candidate before inspecting PostgreSQL: its startup migration
        # must not continue racing a revision check or an old application launch.
        self.compose('stop', '--timeout', '30', 'portal', timeout=60)
        if self.schema() != operation['old_schema']:
            raise RuntimeError('Database migrated; manual recovery is required')
        if (operation.get('candidate_started') and operation['candidate_schema'] != operation['old_schema']
                and operation['phase'] != 'verified'):
            raise RuntimeError('Migration may have partially run; manual recovery is required')
        operation['phase'] = 'rolling_back'
        self.save(operation)
        command(['docker', 'tag', operation['old_runner'], self.config.runner_image])
        self.select(operation['old_code'], operation['old_image'], operation['old_revision'])
        self.compose('up', '-d', '--no-build', '--pull', 'never', '--no-deps', '--force-recreate', 'portal', timeout=180)
        operation['phase'] = 'rolled_back'
        self.save(operation)
        return {'revision': operation['old_revision']}

    def resume(self):
        operation = self.operation()
        if operation and operation['phase'] not in ('backup_pending', 'backed_up', 'verified', 'rolled_back', 'complete', 'cancelled'):
            raise RuntimeError('Activation is uncertain; maintenance must remain enabled')
        if operation and operation['phase'] not in ('complete', 'cancelled'):
            for name in operation['active_agents']:
                command(['systemctl', 'start', name], timeout=60)
            if operation['phase'] == 'verified':
                # Prepare the worker replacement while workload admission is
                # still closed. The daemon execs it after successful completion.
                candidate = Path(operation['candidate']) / 'updater/run.py'
                if not candidate.is_file():
                    raise RuntimeError('Candidate updater entry point is missing')
                atomic(self.config.worker_path, candidate.read_text(encoding='utf-8'), 0o755)
        try:
            result = self.control('resume')
            if result['maintenance']:
                raise RuntimeError('Maintenance was not released')
            if operation and operation['phase'] not in ('complete', 'cancelled'):
                operation['phase'] = 'complete' if operation['phase'] in ('verified', 'rolled_back') else 'cancelled'
                self.save(operation)
        except Exception:
            # Admission may already have opened: close it again and require
            # operator recovery. The worker must never roll back a resume error.
            try:
                self.control('drain')
            except Exception:
                pass
            raise
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, help='Root-owned host settings JSON')
    parser.add_argument('command', choices=('current', 'prepare', 'drain', 'idle', 'backup', 'activate', 'health', 'resume', 'rollback'))
    parser.add_argument('arguments', nargs='*')
    args = parser.parse_args()
    try:
        adapter = Adapter(HostConfig.load(Path(args.config)))
        operation = adapter.control if args.command in ('drain', 'idle') else getattr(adapter, args.command)
        result = operation(args.command) if args.command in ('drain', 'idle') else operation(*args.arguments)
        print(json.dumps(result))
        return 0
    except Exception:
        print('Portal updater adapter failed; inspect the root-owned activation journal and host services', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
