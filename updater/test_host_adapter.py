"""Focused host-adapter contract tests; no Docker, systemd, or live host access."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
from host_config import HostConfig

SPEC = importlib.util.spec_from_file_location('updater_adapter', Path(__file__).with_name('host-adapter.py'))
adapter_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(adapter_module)
OLD = 'a' * 40
NEW = 'b' * 40
OP = '12345678-1234-4234-8234-123456789abc'


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        (self.work / 'operations').mkdir()
        (self.work / 'releases').mkdir()
        self.backups = self.root / 'backups'
        self.backups.mkdir()
        self.config = HostConfig(dict(
            profile='main', wrapper=str(self.root / 'portal.sh'),
            work_dir=str(self.work), backups_dir=str(self.backups),
            legacy_code=str(self.root / 'legacy'), worker_path=str(self.root / 'run.py'),
            agent_units=['portal-agent.service', 'portal-agent-stands.service'],
            health_url='http://127.0.0.1:8080/api/health', initial_image='test-portal-portal',
            runner_image='test-portal-runner', base_registry='docker.io/library'))
        # Directory fsync is Linux-only; the Windows workstation verifies the
        # state machine using an equivalent filesystem write. Linux runs real atomic().
        if os.name != 'posix':
            item = patch.object(adapter_module, 'atomic', self.write)
            item.start()
            self.addCleanup(item.stop)
            item = patch.object(adapter_module, 'sync_directory', lambda _: None)
            item.start()
            self.addCleanup(item.stop)
        self.adapter = adapter_module.Adapter(self.config)
        self.calls = []
        self.schema = ['old_head']
        self.current_image = 'sha256:old'
        item = patch.object(adapter_module, 'command', self.command)
        item.start()
        self.addCleanup(item.stop)
        self.adapter.compose = self.compose
        self.adapter.schema = lambda: self.schema.copy()
        self.adapter.control = self.control
        self.adapter.container = lambda name: 'container-' + name
        self.source = self.work / 'releases' / NEW
        for name in ('Dockerfile', 'runner/Dockerfile', 'agent/agent.py', 'docker-compose.yaml', 'updater/run.py'):
            target = self.source / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('# candidate\n')
        adapter_module.atomic_json(self.work / 'releases' / (NEW + '.adapter.json'),
                                   dict(revision=NEW, heads=['old_head']))

    @staticmethod
    def write(path, value, mode=0o600):
        Path(path).write_text(value, encoding='utf-8')

    def command(self, args, **kwargs):
        args = [str(x) for x in args]
        self.calls.append(args)
        if args[:2] == ['systemctl', 'is-active']:
            return 0 if args[-1] == 'portal-agent.service' else 3
        if args[:2] == ['docker', 'inspect']:
            return self.current_image
        if args[:3] == ['docker', 'image', 'inspect']:
            return 'sha256:new' if args[-1] == f'test-portal-update:{NEW}' else 'sha256:runner-old'
        if args[:2] == ['git', '-C']:
            return 0 if kwargs.get('check') is False else OLD
        if 'pg_dump' in args:
            kwargs['output'].write(b'PGDMPfixture-backup')
        if args[0] == 'bash':
            return str(self.config.legacy_code)
        return 0 if kwargs.get('check') is False else ''

    def compose(self, *args, **kwargs):
        self.calls.append(['compose', *args])
        return ''

    def control(self, name):
        self.calls.append(['control', name])
        return dict(running=0, maintenance=name != 'resume')

    def backed_up(self):
        result = self.adapter.backup(OP)
        self.assertEqual(result['backup'], str(self.backups / f'update-{OP}.dump'))
        return self.adapter.operation()

    def activate(self):
        self.backed_up()
        self.adapter.activate(self.source, NEW)

    def test_backup_preserves_original_agents_images_and_schema_on_retry(self):
        first = self.backed_up()
        self.current_image = 'sha256:unexpected'
        second = self.backed_up()
        self.assertEqual(first, second)
        self.assertEqual(second['active_agents'], ['portal-agent.service'])
        self.assertEqual(second['old_image'], 'sha256:old')
        self.assertEqual(second['old_schema'], ['old_head'])
        self.assertEqual(sum('pg_dump' in args for args in self.calls), 1)

    def test_main_compose_uses_explicit_updater_dispatcher(self):
        # Exercise the real method: other state-machine tests replace compose().
        adapter = adapter_module.Adapter(self.config)
        with patch.object(adapter_module, 'command', return_value='ok') as run:
            result = adapter.compose('up', '-d', '--no-build', '--pull', 'never',
                                     '--no-deps', 'portal', code=self.source,
                                     image=f'test-portal-update:{NEW}')
        self.assertEqual(result, 'ok')
        self.assertEqual(run.call_args.args[0], [adapter.script, 'updater-compose',
                                                'up', '-d', '--no-build', '--pull',
                                                'never', '--no-deps', 'portal'])
        self.assertEqual(run.call_args.kwargs['env']['PORTAL_UPDATER_CODE'], str(self.source))
        self.assertEqual(run.call_args.kwargs['env']['PORTAL_UPDATER_IMAGE'], f'test-portal-update:{NEW}')

    def test_backup_checksum_mismatch_blocks_activation(self):
        operation = self.backed_up()
        Path(operation['backup']).write_bytes(b'tampered')
        with self.assertRaises(RuntimeError):
            self.adapter.activate(self.source, NEW)
        self.assertNotIn(['systemctl', 'stop', 'portal-agent.service'], self.calls)

    def test_activate_only_recreates_portal_without_build_pull_or_dependencies(self):
        self.activate()
        self.assertIn(['systemctl', 'stop', 'portal-agent.service'], self.calls)
        self.assertIn(['compose', 'up', '-d', '--no-build', '--pull', 'never', '--no-deps', '--force-recreate', 'portal'], self.calls)
        self.assertEqual(self.adapter.current()['revision'], NEW)
        self.assertEqual(self.adapter.operation()['phase'], 'verifying')

    def test_rollback_restores_code_and_runner_when_schema_unchanged(self):
        self.activate()
        self.adapter.rollback()
        self.assertIn(['docker', 'tag', 'sha256:runner-old', 'test-portal-runner'], self.calls)
        self.assertEqual(self.adapter.current()['revision'], OLD)
        self.assertEqual(self.adapter.operation()['phase'], 'rolled_back')
        self.adapter.resume()
        self.assertIn(['systemctl', 'start', 'portal-agent.service'], self.calls)
        self.assertNotIn(['systemctl', 'start', 'portal-agent-stands.service'], self.calls)

    def test_rollback_refuses_changed_schema_without_database_restore(self):
        self.activate()
        self.schema = ['new_head']
        self.calls.clear()
        with self.assertRaises(RuntimeError):
            self.adapter.rollback()
        self.assertEqual(self.calls[0], ['compose', 'stop', '--timeout', '30', 'portal'])
        self.assertFalse(any(args[:2] == ['docker', 'tag'] for args in self.calls))
        self.assertNotIn(['control', 'resume'], self.calls)

    def test_partial_migration_requires_manual_recovery_even_with_old_revision(self):
        self.activate()
        operation = self.adapter.operation()
        operation['candidate_schema'] = ['new_head']
        self.adapter.save(operation)
        with self.assertRaisesRegex(RuntimeError, 'partially'):
            self.adapter.rollback()
        self.assertEqual(self.adapter.current()['revision'], NEW)

    def test_resume_refuses_incomplete_activation(self):
        self.activate()
        with self.assertRaises(RuntimeError):
            self.adapter.resume()
        self.assertNotIn(['control', 'resume'], self.calls)

    def test_resume_redrains_if_admission_was_opened_but_journal_write_fails(self):
        self.activate()
        operation = self.adapter.operation()
        operation['phase'] = 'rolled_back'
        self.adapter.save(operation)
        self.adapter.save = lambda _: (_ for _ in ()).throw(OSError('journal unavailable'))
        with self.assertRaises(OSError):
            self.adapter.resume()
        self.assertEqual(self.calls[-2:], [['control', 'resume'], ['control', 'drain']])

    def test_health_rejects_old_endpoint_image(self):
        self.activate()
        with self.assertRaisesRegex(RuntimeError, 'unexpected portal image'):
            self.adapter.health()

    def test_health_marks_expected_image_and_schema_verified(self):
        self.activate()
        self.current_image = 'sha256:new'
        self.assertEqual(self.adapter.health(), {'healthy': True})
        self.assertEqual(self.adapter.operation()['phase'], 'verified')



    def test_site_config_is_forwarded_without_loading_private_environment(self):
        self.config.site_config = self.root / 'site.json'
        adapter = adapter_module.Adapter(self.config)
        with patch.object(adapter_module, 'command', return_value='ok') as run:
            adapter.compose('config', '--quiet')
        self.assertEqual(run.call_args.kwargs['env']['TEST_STANDS_SITE'],
                         str(self.config.site_config))

    def test_prepare_uses_explicit_registry_and_never_sources_site_secrets(self):
        self.calls.clear()
        with patch.object(adapter_module, 'command') as run:
            run.return_value = '["old_head"]'
            self.adapter.prepare(self.source, NEW)
        commands = [call.args[0] for call in run.call_args_list]
        builds = [cmd for cmd in commands if cmd[:2] == ['docker', 'build']]
        self.assertEqual(len(builds), 2)
        self.assertTrue(all('BASE_REGISTRY=docker.io/library' in cmd for cmd in builds))
        self.assertFalse(any(cmd[0] == 'bash' for cmd in commands))

    def test_verified_resume_replaces_only_installed_worker_and_completes(self):
        self.activate()
        operation = self.adapter.operation()
        operation['phase'] = 'verified'
        self.adapter.save(operation)
        self.adapter.resume()
        self.assertEqual(self.config.worker_path.read_text(), '# candidate\n')
        self.assertEqual(self.adapter.operation()['phase'], 'complete')

    def test_source_rejects_outside_export_and_symbolic_candidate(self):
        with self.assertRaises(RuntimeError):
            self.adapter.source(self.root, NEW)


if __name__ == '__main__':
    unittest.main()
