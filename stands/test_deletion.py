"""Destructive lifecycle safety with a fake daemon; never deletes live Docker data."""
import hashlib
import json
import os
from pathlib import Path
import unittest
from unittest import mock

from stands import runtime, stand
from stands import test_runtime as fixtures


class DeletionTests(unittest.TestCase):
    setUp = fixtures.RuntimeTests.setUp
    write_snapshot = fixtures.RuntimeTests.write_snapshot
    docker = fixtures.RuntimeTests.docker
    state = fixtures.RuntimeTests.state

    def prepare(self):
        self.execution = runtime.run(self.root, ports={'baseUrl': 49123})
        self.project = self.execution['project_name']
        self.identity = {'stand': 'one', 'project': 'DEMO', 'target_host': 'local',
                         'profile': self.snapshot['profile'], 'template_sha256': self.snapshot['template_sha256'],
                         'ports': {'baseUrl': 49123}}
        runtime.atomic_json(self.root / '.worker-identity.json', self.identity)
        self.volumes = {self.project + '_data': {'Name': self.project + '_data', 'Labels': {
            'com.docker.compose.project': self.project, 'com.docker.compose.volume': 'data'}}}
        self.containers = [{'Id': 'a' * 64, 'Config': {'Labels': {
            'com.docker.compose.project': self.project, 'com.docker.compose.service': 'api',
            'com.docker.compose.project.config_files': str(self.root / 'runtime.effective.json'),
            'com.docker.compose.project.working_dir': str(self.root)}},
            'Mounts': [{'Type': 'volume', 'Name': self.project + '_data'}]}]
        self.resource_calls = []
        self.down_fail = False
        self.foreign_user = False
        self.networks = {}
        self.images = {}
        self.image_failure = None

    def call(self, argv, log, *, capture=False):
        self.resource_calls.append(argv)
        if argv[:2] == ['docker', 'ps']:
            self.assertIn('--no-trunc', argv)
            if any(value.startswith('volume=') for value in argv) and self.foreign_user:
                return 'b' * 64
            return '\n'.join(container['Id'] for container in self.containers)
        if argv[:3] == ['docker', 'container', 'inspect']:
            return json.dumps([container for container in self.containers if container['Id'] in argv[3:]])
        if argv[:3] == ['docker', 'container', 'unpause']:
            changed = 0
            for container in self.containers:
                if container['Id'] in argv[3:] and changed < getattr(self, 'unpause_limit', len(self.containers)):
                    container['State']['Status'] = 'running'
                    changed += 1
            if getattr(self, 'unpause_failure', False):
                raise runtime.CommandFailed('synthetic partial unpause failure')
            return ''
        if argv[:3] == ['docker', 'volume', 'ls']:
            return '\n'.join(self.volumes)
        if argv[:3] == ['docker', 'volume', 'inspect']:
            return json.dumps([self.volumes[argv[-1]]])
        if argv[:3] == ['docker', 'network', 'ls']:
            return '\n'.join(self.networks)
        if argv[:3] == ['docker', 'network', 'inspect']:
            return json.dumps([self.networks[argv[-1]]])
        if argv[:3] == ['docker', 'image', 'ls']:
            return '\n'.join(self.images)
        if argv[:3] == ['docker', 'image', 'inspect']:
            return json.dumps([self.images[argv[-1]]])
        if argv[:3] == ['docker', 'image', 'rm']:
            self.assertEqual(argv[3], '--no-prune')
            if argv[-1] == self.image_failure:
                raise stand.StandError('image removal failed')
            del self.images[argv[-1]]
            return ''
        if 'down' in argv:
            self.assertFalse(any((container.get('State') or {}).get('Status') == 'paused' for container in self.containers))
            if self.down_fail:
                raise stand.StandError('partial down failed')
            self.containers = []
            self.volumes = {}
            return ''
        if argv == ['docker', 'compose', 'version']:
            return 'Docker Compose version v2'
        if argv[:2] == ['docker', 'info']:
            return 'linux'
        raise AssertionError(argv)

    def delete(self, **kwargs):
        with mock.patch.object(runtime.Executor, 'call', side_effect=self.call):
            return runtime.delete(self.root, stand_id='one', project='DEMO', target_host='local', **kwargs)

    def alter_config(self, change):
        path = self.root / 'runtime.effective.json'
        config = stand.read_json(path)
        change(config)
        runtime.atomic_json(path, config)
        state = self.state()
        state['effective_sha256'] = hashlib.sha256(stand.canonical(config)).hexdigest()
        runtime.atomic_json(self.root / 'execution.json', state)

    def assert_no_down(self):
        self.assertFalse(any('down' in argv for argv in self.resource_calls))

    def test_paused_deletion_unpauses_only_verified_paused_ids_before_scoped_down(self):
        self.prepare()
        self.containers[0]['State'] = {'Status': 'paused'}
        exited = json.loads(json.dumps(self.containers[0]))
        exited['Id'] = 'b' * 64
        exited['Config']['Labels']['com.docker.compose.service'] = 'runner'
        exited['State']['Status'] = 'exited'
        self.containers.append(exited)
        self.assertEqual(self.delete()['cleanup_phase'], 'complete')
        unpause = ['docker', 'container', 'unpause', 'a' * 64]
        self.assertIn(unpause, self.resource_calls)
        self.assertLess(self.resource_calls.index(unpause), next(i for i, argv in enumerate(self.resource_calls) if 'down' in argv))
        self.assertFalse(self.containers)
        self.assertFalse(self.volumes)

    def test_partial_unpause_failure_preserves_data_and_retry_unpauses_only_the_remainder(self):
        self.prepare()
        self.containers[0]['State'] = {'Status': 'paused'}
        other = json.loads(json.dumps(self.containers[0]))
        other['Id'] = 'b' * 64
        other['Config']['Labels']['com.docker.compose.service'] = 'runner'
        self.containers.append(other)
        self.unpause_limit, self.unpause_failure = 1, True
        with self.assertRaisesRegex(runtime.CommandFailed, 'partial unpause'):
            self.delete()
        self.assert_no_down()
        self.assertTrue(self.volumes)
        self.assertNotEqual(self.state()['status'], 'deleted')
        self.unpause_limit, self.unpause_failure = 99, False
        self.assertEqual(self.delete()['status'], 'deleted')
        unpauses = [argv for argv in self.resource_calls if argv[:3] == ['docker', 'container', 'unpause']]
        self.assertEqual(unpauses[-1][3:], ['b' * 64])

    def test_foreign_or_cancelled_deletion_never_unpauses_containers(self):
        self.prepare()
        self.containers[0]['State'] = {'Status': 'paused'}
        volume = self.volumes[self.project + '_data']
        volume['Labels']['com.docker.compose.project'] = 'foreign'
        with self.assertRaisesRegex(stand.StandError, 'foreign named volume'):
            self.delete()
        volume['Labels']['com.docker.compose.project'] = self.project
        with self.assertRaises(runtime.Cancelled):
            self.delete(cancel=lambda: True)
        self.assert_no_down()
        self.assertFalse(any(argv[:3] == ['docker', 'container', 'unpause'] for argv in self.resource_calls))
        self.assertEqual(self.containers[0]['State']['Status'], 'paused')

    def test_delete_requires_confirmed_unpause_and_accepts_an_authoritative_result_after_command_error(self):
        self.prepare()
        self.containers[0]['State'] = {'Status': 'paused'}
        self.unpause_limit = 0
        with self.assertRaisesRegex(stand.StandError, 'did not resume'):
            self.delete()
        self.assert_no_down()
        self.assertTrue(self.volumes)
        self.unpause_limit, self.unpause_failure = 99, True
        self.assertEqual(self.delete()['status'], 'deleted')
        self.assertFalse(self.volumes)

    def test_scoped_down_removes_bind_data_preserves_reports_and_retries_idempotently(self):
        self.prepare()
        data = self.root / 'data'
        data.mkdir()
        (data / 'db.sqlite').write_text('stand data')
        report = self.root / self.execution['attempts'][0]['output_dir'] / 'keep.html'
        report.write_text('keep report')
        self.alter_config(lambda config: config['services']['api']['volumes'].append(
            {'type': 'bind', 'source': str(data), 'target': '/data2'}))
        self.assertEqual(self.delete()['status'], 'deleted')
        self.assertFalse(data.exists())
        self.assertEqual(report.read_text(), 'keep report')
        down = next(argv for argv in self.resource_calls if 'down' in argv)
        self.assertEqual(down[-3:], ['down', '--volumes', '--remove-orphans'])
        self.assertEqual(down[down.index('--project-name') + 1], self.project)
        self.assertEqual(down[down.index('--file') + 1], str(self.root / 'runtime.effective.json'))
        self.resource_calls.clear()
        self.assertEqual(self.delete()['status'], 'deleted')
        self.assertEqual(self.resource_calls, [])
        self.assertTrue((self.root / 'snapshot.json').is_file())
        for name in ('contexts', '.runtime.env', 'runtime.override.json', 'runtime.effective.json'):
            self.assertFalse((self.root / name).exists())
        for name in ('execution.json', '.worker-identity.json', stand.MARKER, 'logs'):
            self.assertTrue((self.root / name).exists())
        self.assertEqual(self.state()['cleanup_phase'], 'complete')

    def add_image(self, service, **labels):
        tag = f'{self.project}-{service}:latest'
        self.images[tag] = {'Id': 'sha256:' + 'd' * 64, 'RepoTags': [tag], 'Config': {'Labels': {
            'com.docker.compose.project': self.project, 'com.docker.compose.service': service, **labels}}}
        return tag

    def test_removes_owned_default_tag_and_preserves_shared_alias_and_foreign_images(self):
        self.prepare()
        owned = self.add_image('api')
        alias = 'shared-api:stable'
        self.images[owned]['RepoTags'].append(alias)
        self.images[alias] = self.images[owned]
        foreign = self.add_image('runner', **{'com.docker.compose.project': 'foreign'})
        unrelated = self.add_image('unrelated')
        self.delete()
        self.assertEqual(set(self.images), {alias, foreign, unrelated})
        removals = [argv for argv in self.resource_calls if argv[:3] == ['docker', 'image', 'rm']]
        self.assertEqual(removals, [['docker', 'image', 'rm', '--no-prune', owned]])
        self.assertLess(next(i for i, argv in enumerate(self.resource_calls) if 'down' in argv),
                        self.resource_calls.index(removals[0]))

    def test_custom_image_and_wrong_service_label_are_preserved(self):
        self.prepare()
        self.add_image('api', **{'com.docker.compose.service': 'other-service'})
        self.add_image('runner')
        self.alter_config(lambda config: config['services']['runner'].update(image='custom-runner:latest'))
        before = set(self.images)
        self.delete()
        self.assertEqual(set(self.images), before)
        self.assertFalse(any(argv[:3] == ['docker', 'image', 'rm'] for argv in self.resource_calls))

    def test_partial_image_removal_keeps_inputs_and_bind_data_until_retry(self):
        self.prepare()
        owned = self.add_image('api')
        self.image_failure = self.add_image('runner')
        data = self.root / 'data.sqlite'
        data.write_text('stand data')
        self.alter_config(lambda config: config['services']['api']['volumes'].append(
            {'type': 'bind', 'source': str(data), 'target': '/data2'}))
        with self.assertRaisesRegex(stand.StandError, 'image removal failed'):
            self.delete()
        self.assertNotIn(owned, self.images)
        self.assertTrue(data.exists())
        self.assertTrue((self.root / 'contexts').exists())
        self.assertNotIn('cleanup_phase', self.state())
        self.assertEqual(self.state()['deletions'][-1]['status'], 'failed')
        self.image_failure = None
        self.resource_calls.clear()
        self.assertEqual(self.delete()['cleanup_phase'], 'complete')
        self.assertFalse(self.images)
        self.assertFalse(data.exists())
        self.assertFalse(any(argv == ['docker', 'image', 'inspect', owned] for argv in self.resource_calls))

    def test_legacy_deleted_execution_still_cleans_images_and_inputs(self):
        self.prepare()
        tag = self.add_image('api')
        state = self.state()
        state['status'] = 'deleted'
        runtime.atomic_json(self.root / 'execution.json', state)
        self.containers = []
        self.volumes = {}
        self.assertEqual(self.delete()['cleanup_phase'], 'complete')
        self.assertNotIn(tag, self.images)
        self.assertFalse((self.root / 'contexts').exists())

    def test_partial_context_cleanup_retries_without_context_validation_or_docker(self):
        self.prepare()
        rmtree = runtime.shutil.rmtree

        def partial(path):
            self.assertEqual(path, self.root / 'contexts')
            rmtree(path / 'api')
            raise OSError('partial context cleanup')

        with mock.patch.object(runtime.shutil, 'rmtree', side_effect=partial):
            with self.assertRaisesRegex(OSError, 'partial context cleanup'):
                self.delete()
        self.assertEqual(self.state()['cleanup_phase'], 'files')
        failed = self.state()['deletions'][-1]
        self.assertEqual(failed['status'], 'failed')
        self.assertEqual(failed['error'], 'partial context cleanup')
        self.assertFalse((self.root / 'contexts/api').exists())
        self.resource_calls.clear()
        self.assertEqual(self.delete()['cleanup_phase'], 'complete')
        self.assertEqual(self.resource_calls, [])
        self.assertFalse((self.root / 'contexts').exists())
        self.assertEqual(self.state()['deletions'][-2], failed)
        self.assertEqual(self.state()['deletions'][-1]['status'], 'success')
        self.assertEqual(self.state()['deletions'][-1]['phase'], 'files')
        self.assertNotIn('error', self.state()['deletions'][-1])

    def test_runtime_configuration_directory_is_never_deleted_recursively(self):
        self.prepare()
        state = self.state()
        state['cleanup_phase'] = 'files'
        runtime.atomic_json(self.root / 'execution.json', state)
        path = self.root / 'runtime.override.json'
        path.unlink()
        path.mkdir()
        report = path / 'keep.html'
        report.write_text('keep report')
        with self.assertRaisesRegex(stand.StandError, 'must be a file'):
            self.delete()
        self.assertEqual(report.read_text(), 'keep report')
        self.assertTrue((self.root / 'contexts').exists())
        self.assertEqual(self.resource_calls, [])

    def test_missing_workspace_and_prepared_workspace_need_no_daemon(self):
        missing = self.root / 'never-built'
        self.assertEqual(runtime.delete(missing, stand_id='one', project='DEMO', target_host='local', workspace_required=False)['status'], 'deleted')
        with self.assertRaisesRegex(stand.StandError, 'workspace is missing'):
            runtime.delete(missing, stand_id='one', project='DEMO', target_host='local', workspace_required=True)
        runtime.atomic_json(self.root / '.worker-identity.json', {
            'stand': 'one', 'project': 'DEMO', 'profile': self.snapshot['profile'],
            'template_sha256': self.snapshot['template_sha256']})
        calls = len(self.commands)
        self.assertEqual(runtime.delete(self.root, stand_id='one', project='DEMO', target_host='local')['status'], 'deleted')
        self.assertEqual(len(self.commands), calls)
        self.assertFalse((self.root / 'contexts').exists())
        self.assertEqual(runtime.delete(self.root, stand_id='one', project='DEMO', target_host='local')['status'], 'deleted')
        self.assertEqual(len(self.commands), calls)

    def test_identity_host_snapshot_hash_and_lock_fail_before_daemon(self):
        self.prepare()
        for field, value in (('stand', 'another'), ('project', 'OTHER'), ('target_host', 'other-host'), ('template_sha256', '0' * 64)):
            with self.subTest(field=field):
                runtime.atomic_json(self.root / '.worker-identity.json', dict(self.identity, **{field: value}))
                with self.assertRaises(stand.StandError):
                    self.delete()
                self.assert_no_down()
        runtime.atomic_json(self.root / '.worker-identity.json', self.identity)
        lock = self.root / '.execution.lock'
        lock.write_text('another worker')
        with self.assertRaisesRegex(stand.StandError, 'locked'):
            self.delete()
        self.assertEqual(lock.read_text(), 'another worker')

    def test_changed_effective_hash_and_foreign_fixed_volume_fail_before_down(self):
        self.prepare()
        path = self.root / 'runtime.effective.json'
        original = path.read_text()
        path.write_text('{}')
        with self.assertRaisesRegex(stand.StandError, 'changed effective'):
            self.delete()
        path.write_text(original)
        self.alter_config(lambda config: config['volumes']['data'].update(name='foreign_data'))
        with self.assertRaisesRegex(stand.StandError, 'fixed-name'):
            self.delete()
        self.assert_no_down()

    def test_foreign_volume_labels_and_shared_users_block_all_destructive_commands(self):
        self.prepare()
        volume = self.volumes[self.project + '_data']
        volume['Labels']['com.docker.compose.project'] = 'other'
        with self.assertRaisesRegex(stand.StandError, 'foreign named volume'):
            self.delete()
        volume['Labels']['com.docker.compose.project'] = self.project
        self.foreign_user = True
        with self.assertRaisesRegex(stand.StandError, 'shared'):
            self.delete()
        self.assert_no_down()

    def test_container_wrong_configuration_path_and_foreign_orphan_mount_fail(self):
        self.prepare()
        labels = self.containers[0]['Config']['Labels']
        labels['com.docker.compose.project.config_files'] = str(self.root / 'other.json')
        with self.assertRaisesRegex(stand.StandError, 'path mismatch'):
            self.delete()
        labels['com.docker.compose.project.config_files'] = str(self.root / 'runtime.effective.json')
        self.containers[0]['Mounts'][0]['Name'] = 'foreign_database'
        with self.assertRaisesRegex(stand.StandError, 'foreign named volume'):
            self.delete()
        self.assert_no_down()

    def test_network_requires_matching_ownership_and_only_project_containers(self):
        self.prepare()
        name = self.project + '_default'
        network = {'Name': name, 'Labels': {'com.docker.compose.project': self.project,
                   'com.docker.compose.network': 'default'}, 'Containers': {'a' * 64: {}}}
        self.networks[name] = network
        network['Labels']['com.docker.compose.project'] = 'foreign'
        with self.assertRaisesRegex(stand.StandError, 'foreign network'):
            self.delete()
        network['Labels']['com.docker.compose.project'] = self.project
        network['Containers']['b' * 64] = {}
        with self.assertRaisesRegex(stand.StandError, 'network is shared'):
            self.delete()
        self.assert_no_down()
        del network['Containers']['b' * 64]
        self.assertEqual(self.delete()['status'], 'deleted')

    def test_failed_down_leaves_bind_data_and_retry_removes_it(self):
        self.prepare()
        data = self.root / 'data.sqlite'
        data.write_text('keep until complete down')
        self.alter_config(lambda config: config['services']['api']['volumes'].append(
            {'type': 'bind', 'source': str(data), 'target': '/data2'}))
        self.down_fail = True
        with self.assertRaisesRegex(stand.StandError, 'partial down'):
            self.delete()
        self.assertEqual(data.read_text(), 'keep until complete down')
        self.assertEqual(self.state()['deletions'][-1]['status'], 'failed')
        self.assertNotEqual(self.state()['status'], 'deleted')
        self.down_fail = False
        self.assertEqual(self.delete()['status'], 'deleted')
        self.assertFalse(data.exists())

    def test_external_bind_path_and_metadata_bind_are_rejected(self):
        self.prepare()
        for path in (self.root.parent, self.root / 'snapshot.json', self.root / 'contexts/api'):
            original = (self.root / 'runtime.effective.json').read_text()
            original_state = self.state()
            self.alter_config(lambda config: config['services']['api']['volumes'].append(
                {'type': 'bind', 'source': str(path), 'target': '/data2'}))
            with self.subTest(path=path), self.assertRaises(stand.StandError):
                self.delete()
            self.assert_no_down()
            (self.root / 'runtime.effective.json').write_text(original)
            runtime.atomic_json(self.root / 'execution.json', original_state)

    @unittest.skipIf(os.name == 'nt', 'POSIX process groups')
    def test_interrupted_compose_kills_owned_process_group_including_plugins(self):
        process = mock.Mock(pid=4321)
        with mock.patch.object(runtime.os, 'killpg', create=True) as killpg:
            runtime.terminate_command(process, process_group=True)
        self.assertEqual(killpg.call_args_list, [mock.call(4321, runtime.signal.SIGTERM), mock.call(4321, runtime.signal.SIGKILL)])
        self.assertEqual(process.wait.call_count, 2)


if __name__ == '__main__':
    unittest.main()
