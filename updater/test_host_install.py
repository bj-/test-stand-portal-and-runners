"""Host installation validation with temporary files and mocked OS services."""
import importlib.util
import json
from pathlib import Path, PurePosixPath
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import host_config

SPEC = importlib.util.spec_from_file_location('updater_install', Path(__file__).with_name('install.py'))
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class DesiredTests(unittest.TestCase):
    def desired(self, *arguments):
        args = installer.parser().parse_args(['--profile', 'main', '--wrapper', '/etc/site/portal.sh', *arguments])
        with patch.object(host_config, 'Path', PurePosixPath), patch.object(installer, 'Path', PurePosixPath):
            return installer.desired(args)

    def test_defaults_use_public_release_and_separate_trusted_settings(self):
        host, worker, service = self.desired()
        self.assertEqual(worker['repository'], installer.DEFAULT_REPOSITORY)
        self.assertEqual(worker['ref'], 'refs/heads/release')
        self.assertEqual(worker['adapter'], ['/opt/test-portal-updater/adapter.py', '--config',
                                             '/etc/test-portal-updater/host.json'])
        self.assertIn('portal-agent-stands.service', host['agent_units'])
        self.assertIn('ExecStart=/usr/bin/python3 /opt/test-portal-updater/run.py', service)

    def test_demo_profile_and_explicit_site_and_agents(self):
        host, worker, service = self.desired('--profile', 'demo', '--site-config', '/etc/site/demo.json',
                                            '--agent-unit', 'custom-agent.service',
                                            '--after-unit', 'demo-stack-boot.service')
        self.assertEqual(host['agent_units'], ['custom-agent.service'])
        self.assertEqual(host['site_config'], '/etc/site/demo.json')
        self.assertEqual(host['initial_image'], 'demo/test-portal:local')
        self.assertIn('After=docker.service network-online.target demo-stack-boot.service', service)

    def test_rejects_credentials_and_untrusted_queue_paths(self):
        for arguments in (('--repository', 'https://secret@example.invalid/repo.git'),
                          ('--repository', 'https://example.invalid/repo.git?token=secret'),
                          ('--work-dir', '/srv/data/portal/updates/private'),
                          ('--host-config', '/srv/data/portal/updates/host.json'),
                          ('--site-config', '/srv/data/portal/updates/site.json'),
                          ('--wrapper', '/srv/data/portal/updates/portal.sh'),
                          ('--install-dir', '/opt/portal%u'),
                          ('--config', '/opt/test-portal-updater/run.py'),
                          ('--after-unit', 'x.service\nExecStart=oops'),
                          ('--health-url', 'https://example.invalid/api/health')):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.desired(*arguments)

    def test_plan_does_not_install_or_call_systemctl(self):
        with patch.object(sys, 'argv', ['install.py', '--profile', 'main', '--wrapper', '/etc/site/portal.sh', '--plan']), \
                patch.object(host_config, 'Path', PurePosixPath), patch.object(installer, 'Path', PurePosixPath), \
                patch.object(installer, 'install') as install, patch('builtins.print') as output:
            self.assertEqual(installer.main(), 0)
        install.assert_not_called()
        self.assertEqual(json.loads(output.call_args.args[0])['worker']['ref'], 'refs/heads/release')


class PreservationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'worker.json'

    def test_same_structural_settings_keep_scheduler_and_secrets_untouched(self):
        raw = '{"repository":"fixture", "auto_apply":false, "interval_seconds":17}\n'
        self.path.write_text(raw, encoding='utf-8')
        installer.compatible(self.path, {'repository': 'fixture'})
        self.assertEqual(self.path.read_text(encoding='utf-8'), raw)

    def test_changed_repository_ref_or_adapter_refused_without_writes(self):
        raw = '{"repository":"previous", "ref":"refs/heads/previous", "adapter":["/previous"]}\n'
        self.path.write_text(raw, encoding='utf-8')
        for key, value in (('repository', 'new'), ('ref', 'refs/heads/release'), ('adapter', ['/new'])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                installer.compatible(self.path, {key: value})
        self.assertEqual(self.path.read_text(encoding='utf-8'), raw)

    def test_preflight_refuses_existing_config_before_writes_or_service_changes(self):
        wrapper = self.root / 'portal.sh'
        wrapper.write_text('# fixture', encoding='utf-8')
        legacy = self.root / 'legacy'
        legacy.mkdir()
        args = installer.parser().parse_args(['--profile', 'main', '--wrapper', str(wrapper)])
        for name in ('install_dir', 'config', 'host_config', 'environment_file', 'work_dir', 'backups_dir', 'state_dir'):
            setattr(args, name, str(self.root / name))
        args.legacy_code = str(legacy)
        Path(args.config).write_text('{"repository":"previous"}', encoding='utf-8')
        before = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        with patch.object(installer.sys, 'platform', 'linux'), patch.object(installer.os, 'geteuid', return_value=0, create=True), \
                patch.object(installer, 'trusted'), patch.object(installer.os, 'access', return_value=True), \
                patch.object(installer.shutil, 'which', return_value='/fixture/tool'), \
                patch.object(installer.subprocess, 'run') as command, patch.object(installer, 'write') as write:
            with self.assertRaisesRegex(ValueError, 'Existing configuration differs'):
                installer.install(args, {}, dict(repository='new', ref='refs/heads/release',
                                  state_dir=args.state_dir, work_dir=args.work_dir, adapter=['/new']), '')
        command.assert_not_called()
        write.assert_not_called()
        self.assertEqual({str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}, before)


if __name__ == '__main__':
    unittest.main()
