"""Portable control and data contracts using synthetic resources only."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import unittest
from unittest import mock

from stands import data_modules, runtime, stand, worker
from stands import test_runtime as runtime_fixtures
from stands import test_deletion as deletion_fixtures
from stands import test_worker as worker_fixtures


class ControlTests(unittest.TestCase):
    setUp = runtime_fixtures.RuntimeTests.setUp
    write_snapshot = runtime_fixtures.RuntimeTests.write_snapshot
    docker = runtime_fixtures.RuntimeTests.docker
    state = runtime_fixtures.RuntimeTests.state
    resource_call = deletion_fixtures.DeletionTests.call

    def prepare(self):
        self.template['lifecycle']['deploy'][0]['argv'] = ['docker', 'compose', 'up', '-d', 'api']
        self.write_snapshot()
        deletion_fixtures.DeletionTests.prepare(self)
        self.containers[0]['State'] = {'Status': 'running', 'Health': {'Status': 'healthy'}}

    def add_container(self, char, service, status, *, one_off=False):
        container = copy.deepcopy(self.containers[0])
        container['Id'] = char * 64
        container['Config']['Labels']['com.docker.compose.service'] = service
        container['Config']['Labels']['com.docker.compose.oneoff'] = str(one_off).lower()
        container['Mounts'] = []
        container['State']['Status'] = status
        self.containers.append(container)
        return container

    def call(self, argv, log, *, capture=False, capture_stderr=False):
        if argv[:3] == ['docker', 'container', 'inspect']:
            self.resource_calls.append(argv)
            return json.dumps([container for container in self.containers if container['Id'] in argv[3:]])
        if argv[:3] in (['docker', 'container', 'pause'], ['docker', 'container', 'unpause']):
            self.resource_calls.append(argv)
            changed = 0
            for container in self.containers:
                if container['Id'] in argv[3:] and changed < getattr(self, 'freeze_limit', len(self.containers)):
                    container['State']['Status'] = 'paused' if argv[2] == 'pause' else 'running'
                    changed += 1
            if getattr(self, 'freeze_failure', False):
                raise runtime.CommandFailed('synthetic partial Docker failure')
            return ''
        if argv[:3] == ['docker', 'container', 'stop']:
            self.resource_calls.append(argv)
            for container in self.containers[:]:
                if container['Id'] in argv[3:] and not getattr(self, 'stop_stuck', False):
                    if runtime.one_off(container):
                        self.containers.remove(container)
                    else:
                        container['State']['Status'] = 'exited'
            if getattr(self, 'stop_failure', False):
                raise runtime.CommandFailed('synthetic partial stop failure')
            return ''
        if argv[:2] == ['docker', 'compose'] and 'start' in argv:
            self.resource_calls.append(argv)
            targets = argv[argv.index('start') + 1:]
            config = stand.read_json(argv[argv.index('--file') + 1])
            self.assertEqual(set(config['services']), set(targets))
            self.assertTrue(all(set((service.get('depends_on') or {})).issubset(targets) for service in config['services'].values()))
            for container in self.containers:
                if not runtime.one_off(container) and runtime.service_name(container) in targets:
                    container['State'] = {'Status': 'running',
                        'Health': {'Status': 'starting' if getattr(self, 'unready', False) else 'healthy'}}
            return ''
        if argv[:3] == ['docker', 'container', 'restart']:
            self.resource_calls.append(argv)
            for container in self.containers:
                container['State'] = {'Status': 'running', 'Health': {'Status': 'starting' if getattr(self, 'unready', False) else 'healthy'}}
            return ''
        if argv[:3] == ['docker', 'container', 'logs']:
            self.resource_calls.append(argv)
            self.assertTrue(capture_stderr)
            return 'safe log\nPASSWORD=do-not-publish\n'
        return self.resource_call(argv, log, capture=capture)

    def control(self, action, **kwargs):
        with mock.patch.object(runtime.Executor, 'call', side_effect=self.call):
            return runtime.control(self.root, stand_id='one', project='DEMO', target_host='local', action=action, **kwargs)

    def prepare_freeze(self):
        self.template['profiles']['laptop']['services'].extend(['database', 'init'])
        def config(value):
            value['services']['api']['depends_on'] = {'database': {'condition': 'service_healthy'},
                                                      'init': {'condition': 'service_completed_successfully'}}
            value['services']['database'] = {'image': 'database:fixture'}
            value['services']['init'] = {'image': 'initializer:fixture'}
        self.config_mutation = config
        self.prepare()
        self.containers[0]['State'] = {'Status': 'running', 'Health': {'Status': 'unhealthy'}}
        for char, service, status in [('b', 'database', 'running'), ('c', 'init', 'exited'), ('d', 'runner', 'exited')]:
            self.add_container(char, service, status)

    def freeze_calls(self):
        return [argv for argv in self.resource_calls if argv[:3] in
                (['docker', 'container', 'pause'], ['docker', 'container', 'unpause'])]

    def test_pause_resume_freeze_only_runtime_ids_and_preserve_limited_data_and_history(self):
        self.prepare_freeze()
        saved = {name: (self.root / name).read_bytes() for name in
                 ('snapshot.json', 'execution.json', '.worker-identity.json', 'runtime.effective.json')}
        volumes, ids, events = copy.deepcopy(self.volumes), [container['Id'] for container in self.containers], list(self.events)
        paused = self.control('pause')
        self.assertEqual({service['service'] for service in paused['services']}, {'api', 'database'})
        self.assertTrue(all(service['state'] == 'paused' for service in paused['services']))
        resumed = self.control('resume')
        self.assertTrue(all(service['state'] == 'running' for service in resumed['services']))
        self.assertTrue(all(service['health'] == 'unhealthy' for service in resumed['services']))
        self.assertEqual(self.freeze_calls(), [['docker', 'container', 'pause', 'a' * 64, 'b' * 64],
                                             ['docker', 'container', 'unpause', 'a' * 64, 'b' * 64]])
        self.assertEqual([container['State']['Status'] for container in self.containers[2:]], ['exited', 'exited'])
        self.assertEqual(ids, [container['Id'] for container in self.containers])
        self.assertEqual(saved, {name: (self.root / name).read_bytes() for name in saved})
        self.assertEqual(self.volumes, volumes)
        self.assertEqual(self.events, events)
        self.assertEqual(list(self.root.glob('runtime.power-*.json')), [])

    def test_pause_resume_are_idempotent_and_partial_failures_retry_only_remaining_ids(self):
        self.prepare_freeze()
        for action, desired in [('pause', 'paused'), ('resume', 'running')]:
            with self.subTest(action=action):
                self.freeze_limit, self.freeze_failure = 1, True
                with self.assertRaisesRegex(runtime.CommandFailed, 'partial'):
                    self.control(action)
                self.assertEqual(self.containers[0]['State']['Status'], desired)
                self.assertNotEqual(self.containers[1]['State']['Status'], desired)
                self.freeze_limit, self.freeze_failure = 99, False
                self.control(action)
                self.assertEqual(self.freeze_calls()[-1][3:], ['b' * 64])
                calls = len(self.freeze_calls())
                self.control(action)
                self.assertEqual(len(self.freeze_calls()), calls)

    def test_pause_resume_refuse_invalid_mixed_states_missing_duplicates_and_cancel_before_mutation(self):
        self.prepare_freeze()
        for action in ('pause', 'resume'):
            for status in ('exited', 'created', 'dead', 'restarting', 'unknown', None):
                with self.subTest(action=action, status=status):
                    self.containers[1]['State']['Status'] = status
                    with self.assertRaisesRegex(stand.StandError, 'running or paused'):
                        self.control(action)
            self.containers[1]['State']['Status'] = 'running'
            with self.assertRaises(runtime.Cancelled):
                self.control(action, cancel=lambda: True)
            missing = self.containers.pop(1)
            with self.assertRaisesRegex(stand.StandError, 'missing'):
                self.control(action)
            self.containers.insert(1, missing)
            duplicate = copy.deepcopy(missing)
            duplicate['Id'] = 'e' * 64
            self.containers.append(duplicate)
            with self.assertRaisesRegex(stand.StandError, 'duplicated'):
                self.control(action)
            self.containers.pop()
        self.assertEqual(self.freeze_calls(), [])

    def test_pause_reports_success_only_after_complete_inspection_even_for_nonzero_command(self):
        self.prepare_freeze()
        self.freeze_failure = True
        self.assertTrue(all(service['state'] == 'paused' for service in self.control('pause')['services']))
        self.freeze_failure, self.freeze_limit = False, 0
        with self.assertRaisesRegex(stand.StandError, 'requested state'):
            self.control('resume')
        self.freeze_limit = 99
        called = False
        def incomplete(argv, log, **kwargs):
            nonlocal called
            value = self.call(argv, log, **kwargs)
            if argv[:3] == ['docker', 'container', 'unpause']:
                called = True
            if called and argv[:3] == ['docker', 'container', 'inspect']:
                return json.dumps(json.loads(value)[:1])
            return value
        with mock.patch.object(runtime.Executor, 'call', side_effect=incomplete):
            with self.assertRaisesRegex(stand.StandError, 'incomplete pause status'):
                runtime.control(self.root, stand_id='one', project='DEMO', target_host='local', action='resume')

    def test_pause_resume_reject_foreign_or_changed_workspace_before_mutation(self):
        self.prepare_freeze()
        for action in ('pause', 'resume'):
            runtime.atomic_json(self.root / '.worker-identity.json', dict(self.identity, target_host='foreign'))
            with self.assertRaisesRegex(stand.StandError, 'ownership mismatch'):
                self.control(action)
            runtime.atomic_json(self.root / '.worker-identity.json', self.identity)
            path = self.root / 'runtime.effective.json'
            saved = path.read_bytes()
            path.write_text('{}')
            with self.assertRaisesRegex(stand.StandError, 'changed effective'):
                self.control(action)
            path.write_bytes(saved)
            volume = self.volumes[self.project + '_data']
            volume['Labels']['com.docker.compose.project'] = 'foreign'
            with self.assertRaisesRegex(stand.StandError, 'foreign named volume'):
                self.control(action)
            volume['Labels']['com.docker.compose.project'] = self.project
        self.assertEqual(self.freeze_calls(), [])

    def test_restart_only_inspected_deployed_ids_keeps_data_and_projects_safe_status(self):
        self.prepare()
        self.containers[0]['State'] = {'Status': 'exited', 'Health': {'Status': 'unhealthy'}, 'Error': 'secret'}
        result = self.control('restart')
        self.assertEqual(result, {'services': [{'service': 'api', 'state': 'running', 'health': 'healthy'}]})
        self.assertIn(['docker', 'container', 'restart', 'a' * 64], self.resource_calls)
        self.assertTrue(self.volumes)
        self.assertFalse(any('down' in argv or 'up' in argv for argv in self.resource_calls))
        self.assertNotIn('secret', json.dumps(result))

    def test_power_stops_owned_ids_and_starts_only_runtime_services_from_all_stages(self):
        self.template['profiles']['laptop']['services'].append('app')
        self.template['lifecycle']['healthcheck'][0]['argv'] = [
            'docker', 'compose', 'up', '--wait', '--wait-timeout', '60', 'app']
        def config_with_app(config):
            config['services']['api']['depends_on'] = {'runner': {'condition': 'service_completed_successfully'}}
            config['services']['app'] = {'image': 'app:fixture'}
        self.config_mutation = config_with_app
        self.prepare()
        setup = self.add_container('b', 'runner', 'exited')
        self.add_container('c', 'app', 'running')
        self.add_container('d', 'runner', 'running', one_off=True)
        self.add_container('e', 'abandoned', 'paused')
        original = {name: (self.root / name).read_bytes() for name in ('snapshot.json', 'execution.json', '.worker-identity.json', 'runtime.effective.json')}
        stopped = self.control('stop')['services']
        self.assertEqual({item['service'] for item in stopped}, {'api', 'runner', 'app', 'abandoned'})
        self.assertTrue(all(item['state'] == 'exited' for item in stopped))
        self.assertIn(['docker', 'container', 'stop', *[x * 64 for x in 'acde']], self.resource_calls)
        self.assertIn(['docker', 'container', 'unpause', 'e' * 64], self.resource_calls)
        self.assertEqual(self.control('start')['services'], [
            {'service': service, 'state': 'running', 'health': 'healthy'} for service in ('api', 'app')])
        start, = [argv for argv in self.resource_calls if argv[:2] == ['docker', 'compose'] and 'start' in argv]
        self.assertEqual(start[-3:], ['start', 'api', 'app'])
        self.assertEqual(start[start.index('--project-directory') + 1], str(self.root))
        self.assertTrue(Path(start[start.index('--file') + 1]).name.startswith('runtime.power-'))
        self.assertEqual(setup['State']['Status'], 'exited')
        self.assertTrue(self.volumes)
        self.assertEqual(original, {name: (self.root / name).read_bytes() for name in original})
        self.assertEqual(list(self.root.glob('runtime.power-*.json')), [])
        self.assertFalse(any('up' in argv or 'down' in argv or 'build' in argv for argv in self.resource_calls))

    def test_power_missing_foreign_changed_and_cancelled_inputs_fail_before_compose(self):
        self.prepare()
        for action in ('start', 'stop'):
            with self.subTest(action=action):
                with self.assertRaises(runtime.Cancelled):
                    self.control(action, cancel=lambda: True)
                runtime.atomic_json(self.root / '.worker-identity.json', dict(self.identity, target_host='foreign'))
                with self.assertRaisesRegex(stand.StandError, 'ownership mismatch'):
                    self.control(action)
                runtime.atomic_json(self.root / '.worker-identity.json', self.identity)
        containers, self.containers = self.containers, []
        with self.assertRaisesRegex(stand.StandError, 'missing'):
            self.control('start')
        self.assertEqual(self.control('stop'), {'services': []})
        self.containers = containers
        containers[0]['Config']['Labels']['com.docker.compose.project.config_files'] = str(self.root / 'foreign.json')
        with self.assertRaisesRegex(stand.StandError, 'path mismatch'):
            self.control('stop')
        self.assertFalse(any('start' in argv or 'stop' in argv for argv in self.resource_calls))
        self.assertTrue(self.volumes)

    def test_power_waits_for_confirmation_and_times_out_without_changing_saved_execution(self):
        self.prepare()
        saved = (self.root / 'execution.json').read_bytes()
        self.unready = True
        with self.assertRaisesRegex(stand.StandError, 'requested state'):
            self.control('start', timeout=0.01)
        self.unready, self.stop_stuck = False, True
        with self.assertRaisesRegex(stand.StandError, 'requested state'):
            self.control('stop', timeout=0.01)
        self.assertEqual((self.root / 'execution.json').read_bytes(), saved)
        self.assertTrue(self.volumes)

    def test_stop_checks_the_whole_group_again_and_confirms_even_after_a_command_error(self):
        self.prepare()
        self.stop_failure = True
        self.assertEqual(self.control('stop')['services'][0]['state'], 'exited')
        self.containers[0]['State']['Status'] = 'running'
        def late_container(argv, log, **kwargs):
            value = self.call(argv, log, **kwargs)
            if argv[:3] == ['docker', 'container', 'stop']:
                self.add_container('b', 'abandoned', 'running')
            return value
        self.stop_failure = False
        with mock.patch.object(runtime.Executor, 'call', side_effect=late_container):
            with self.assertRaisesRegex(stand.StandError, 'stop did not reach'):
                runtime.control(self.root, stand_id='one', project='DEMO', target_host='local',
                                action='stop', timeout=0.02)
        self.assertEqual(self.control('stop')['services'][1]['state'], 'exited')

    def test_cold_tmpfs_start_requires_rebuild_but_a_live_mount_keeps_normal_start(self):
        def volatile(config):
            config['volumes']['data'].update(
                driver='local', driver_opts={'type': 'tmpfs', 'device': 'tmpfs', 'o': 'size=8m,mode=0750'})
        self.config_mutation = volatile
        self.prepare()
        self.assertEqual(self.control('start')['services'][0]['state'], 'running')
        self.control('stop')
        old_calls = len(self.resource_calls)
        self.assertEqual(self.control('start'), {'rebuild_required': True})
        self.assertFalse(any('start' in argv or 'up' in argv for argv in self.resource_calls[old_calls:]))

    def test_runtime_targets_include_healthcheck_and_run_dependencies_but_not_tools_or_option_values(self):
        services = {'api': {'depends_on': {'init': {'condition': 'service_completed_successfully'},
                                          'db': {'condition': 'service_healthy'}}},
                    'init': {}, 'db': {}, 'app': {}, '60': {},
                    'smoke': {'depends_on': {'cache': {'condition': 'service_started'}}}, 'cache': {}}
        template = {'lifecycle': {
                    'deploy': [{'argv': ['docker', 'compose', 'up', '-d', 'api', 'init']}],
                    'healthcheck': [{'argv': ['docker', 'compose', 'up', '--wait', '--wait-timeout', '60', 'app']}],
                    'smoke': [{'argv': ['docker', 'compose', 'run', 'smoke', '60']}]},
                    'output_bindings': {'baseUrl': {'service': 'api'}}}
        self.assertEqual(runtime.runtime_targets(template, {'services': services}, list(services)),
                         ({'api', 'db', 'app', 'cache'}, {'init'}))

    def test_status_and_logs_are_read_only_tail_is_fixed(self):
        self.prepare()
        self.containers[0]['State'] = {'Status': 'exited', 'Health': {'Status': 'unhealthy'}}
        self.assertEqual(self.control('status')['services'][0]['state'], 'exited')
        self.assertEqual(self.control('logs')['logs'][0][0], 'api')
        logs = next(argv for argv in self.resource_calls if 'logs' in argv)
        self.assertEqual(logs[-4:], ['--tail', '100', '--timestamps', 'a' * 64])
        self.assertFalse(any('restart' in argv or 'down' in argv for argv in self.resource_calls))

    def test_logs_skip_containers_with_disabled_logging(self):
        self.prepare()
        self.containers[0]['HostConfig'] = {'LogConfig': {'Type': 'none'}}
        result = self.control('logs')
        self.assertEqual(result, {'logs': [('api', 'Журнал контейнера отключен настройками стенда.')]})
        self.assertFalse(any(argv[:3] == ['docker', 'container', 'logs'] for argv in self.resource_calls))

    def test_foreign_host_config_or_profile_is_refused_before_restart(self):
        self.prepare()
        for field, value in [('target_host', 'foreign'), ('profile', 'foreign'), ('ports', {'baseUrl': 33333})]:
            runtime.atomic_json(self.root / '.worker-identity.json', dict(self.identity, **{field: value}))
            with self.subTest(field=field), self.assertRaises(stand.StandError):
                self.control('restart')
        runtime.atomic_json(self.root / '.worker-identity.json', self.identity)
        labels = self.containers[0]['Config']['Labels']
        labels['com.docker.compose.project.config_files'] = str(self.root / 'foreign.json')
        with self.assertRaisesRegex(stand.StandError, 'path mismatch'):
            self.control('restart')
        self.assertFalse(any('restart' in argv for argv in self.resource_calls))

    def test_status_of_legacy_owned_workspace_without_explicit_host_field(self):
        self.prepare()
        del self.identity['target_host']
        runtime.atomic_json(self.root / '.worker-identity.json', self.identity)
        self.assertEqual(self.control('status')['services'][0]['service'], 'api')

    def test_changed_effective_or_unselected_service_never_restarts(self):
        self.prepare()
        path = self.root / 'runtime.effective.json'
        original = path.read_text()
        path.write_text('{}')
        with self.assertRaisesRegex(stand.StandError, 'changed effective'):
            self.control('restart')
        path.write_text(original)
        self.containers[0]['Config']['Labels']['com.docker.compose.service'] = 'foreign-service'
        with self.assertRaisesRegex(stand.StandError, 'unexpected container'):
            self.control('restart')
        self.assertFalse(any('restart' in argv for argv in self.resource_calls))

    def test_empty_restart_is_refused_and_cancel_preserves_resources(self):
        self.prepare()
        with self.assertRaises(runtime.Cancelled):
            self.control('restart', cancel=lambda: True)
        self.assertTrue(self.volumes)
        self.containers = []
        with self.assertRaisesRegex(stand.StandError, 'missing'):
            self.control('restart')

    def test_remote_daemon_and_unready_restart_fail_safely(self):
        self.prepare()
        with mock.patch.dict(runtime.os.environ, {'DOCKER_HOST': 'tcp://remote:2375'}):
            with self.assertRaisesRegex(stand.StandError, 'local Docker'):
                self.control('restart')
        self.assertEqual(self.resource_calls, [])
        self.unready = True
        with self.assertRaisesRegex(stand.StandError, 'did not become ready'):
            self.control('restart', timeout=0.01)
        self.assertTrue(self.volumes)


class DataTests(unittest.TestCase):
    setUp = runtime_fixtures.RuntimeTests.setUp
    write_snapshot = runtime_fixtures.RuntimeTests.write_snapshot
    base_docker = runtime_fixtures.RuntimeTests.docker
    state = runtime_fixtures.RuntimeTests.state

    def docker(self, argv, **kwargs):
        if 'PORTAL_DATA_INPUT=/portal-data/input.json' in argv:
            self.events.append('adapter')
            self.adapter_argv = argv
            directory = Path(argv[argv.index('--volume') + 1].rsplit(':/portal-data', 1)[0])
            self.envelope = stand.read_json(directory / 'input.json')
            kwargs['stderr'].write('adapter SECRET_VALUE=hidden\n')
            output = getattr(self, 'adapter_output', {'ok': True, 'environment': {'USER_ID': 123, 'FEATURE': True, 'OPTION': None}})
            if output is not None:
                runtime.atomic_json(directory / 'output.json', output)
            return subprocess.CompletedProcess(argv, getattr(self, 'adapter_exit', 0), 'stdout SECRET_VALUE=hidden')
        return self.base_docker(argv, **kwargs)

    def enable(self, binding=True):
        module = {'title': 'Synthetic users', 'service': 'api', 'format': 'users.v1', 'argv': ['python', 'adapter.py']}
        if binding:
            module['run_binding'] = 'baseUrl'
        self.template['data_modules'] = {'users': module}
        self.write_snapshot()
        self.entries = [{'module': 'users', 'dataset_id': 1, 'version': 2, 'format': 'users.v1', 'data': {'sensitive': 'payload-never-log'}}]
        self.managed = self.root.parent / 'managed'
        self.context = {'project': 'DEMO', 'stand': 'one', 'target_host': 'local'}

    def run_data(self, **kwargs):
        return runtime.run(self.root, ports={'baseUrl': 49123}, test_data=self.entries,
                           data_context=self.context, managed_run_overlays=self.managed, **kwargs)

    def test_apply_protocol_seed_order_fixed_command_overlay_and_private_io(self):
        self.enable()
        state = self.run_data()
        self.assertLess(self.events.index('seed'), self.events.index('adapter'))
        self.assertLess(self.events.index('adapter'), self.events.index('healthcheck'))
        self.assertEqual(self.envelope, {'protocol': 1, 'operation': 'apply', 'project': 'DEMO', 'stand': 'one',
            'target': 'users', 'format': 'users.v1', 'data': {'sensitive': 'payload-never-log'}, 'query': None,
            'dataset': {'id': 1, 'version': 2}})
        self.assertEqual(self.adapter_argv[self.adapter_argv.index('run'):][:4], ['run', '--rm', '--no-deps', '-T'])
        self.assertEqual(self.adapter_argv[-4:], ['--entrypoint', 'python', 'api', 'adapter.py'])
        path = self.managed / 'DEMO/.local/one--baseUrl.yaml'
        self.assertEqual(stand.read_json(path), {'USER_ID': 123, 'FEATURE': True, 'OPTION': None})
        self.assertTrue(path.with_name(path.name + '.portal-owner.json').is_file())
        self.assertEqual(list(self.root.glob('.portal-data-*')), [])
        for path in self.root.rglob('*'):
            if path.is_file():
                content = path.read_text(encoding='utf-8')
                self.assertNotIn('payload-never-log', content)
                self.assertNotIn('SECRET_VALUE=hidden', content)
        self.assertNotIn('USER_ID', json.dumps(state))

    def test_bad_output_or_exit_fails_seed_without_health_or_publication(self):
        for output, exit_code in [(None, 0), ({'ok': False}, 0), ({'ok': True, 'environment': {'USER': {}}}, 0),
                                  ({'ok': True, 'environment': {'__portal_ca_pem': 'bad'}}, 0), ({'ok': True}, 19)]:
            with self.subTest(output=output, exit_code=exit_code):
                self.enable()
                self.adapter_output, self.adapter_exit = output, exit_code
                self.events.clear()
                with self.assertRaises(stand.StandError):
                    self.run_data(retry=(self.root / 'execution.json').exists())
                self.assertEqual(self.state()['attempts'][-1]['stages'][-1]['name'], 'seed')
                self.assertEqual(self.state()['attempts'][-1]['stages'][-1]['status'], 'failed')
                self.assertNotIn('healthcheck', self.events)
                self.assertFalse(self.managed.exists())
                self.assertEqual(list(self.root.glob('.portal-data-*')), [])

    def test_invalid_claim_data_fails_before_docker(self):
        self.enable()
        entries = self.entries
        for change in [('format', 'wrong'), ('dataset_id', True), ('version', 0), ('module', 'unknown'), ('data', [])]:
            self.entries = [dict(entries[0], **{change[0]: change[1]})]
            with self.subTest(change=change), self.assertRaises(stand.StandError):
                self.run_data()
        self.entries = entries * 2
        with self.assertRaisesRegex(stand.StandError, 'duplicate'):
            self.run_data()
        self.entries = [dict(entries[0], data={'huge': 'x' * (2 * 1024 * 1024)})]
        with self.assertRaisesRegex(stand.StandError, '2 MiB'):
            self.run_data()
        self.assertEqual(self.commands, [])

    def test_run_binding_requires_opt_in_before_any_docker(self):
        self.enable()
        with self.assertRaisesRegex(stand.StandError, 'managed_run_overlays'):
            runtime.run(self.root, test_data=self.entries, data_context=self.context)
        self.assertEqual(self.commands, [])

    def test_modified_manual_overlay_is_preserved_and_cleanup_checks_provenance(self):
        self.enable()
        self.run_data()
        path = self.managed / 'DEMO/.local/one--baseUrl.yaml'
        path.write_text('{"MANUAL": true}')
        with self.assertRaisesRegex(stand.StandError, 'modified settings'):
            self.run_data(retry=True)
        data_modules.cleanup(self.managed, self.snapshot, project='DEMO', stand_id='one', target_host='local', workspace=self.root)
        self.assertEqual(path.read_text(), '{"MANUAL": true}')

    def test_unchanged_generated_overlay_cleanup_and_idempotent_retry(self):
        self.enable()
        self.run_data()
        self.run_data(retry=True)
        path = self.managed / 'DEMO/.local/one--baseUrl.yaml'
        data_modules.cleanup(self.managed, self.snapshot, project='DEMO', stand_id='one', target_host='other', workspace=self.root)
        self.assertTrue(path.exists())
        data_modules.cleanup(self.managed, self.snapshot, project='DEMO', stand_id='one', target_host='local', workspace=self.root)
        self.assertFalse(path.exists())
        self.assertFalse(path.with_name(path.name + '.portal-owner.json').exists())

    def test_all_outputs_validate_before_any_overlay_is_published(self):
        self.enable()
        self.template['data_modules']['other'] = dict(self.template['data_modules']['users'])
        self.template['data_modules']['other'].pop('run_binding')
        self.entries.append(dict(self.entries[0], module='other'))
        self.write_snapshot()
        original = self.docker
        count = 0
        def second_invalid(argv, **kwargs):
            nonlocal count
            if 'PORTAL_DATA_INPUT=/portal-data/input.json' in argv:
                count += 1
                if count == 2:
                    self.adapter_output = {'ok': False}
            return original(argv, **kwargs)
        with mock.patch.object(runtime.subprocess, 'run', side_effect=second_invalid):
            with self.assertRaises(stand.StandError):
                self.run_data()
        self.assertFalse(self.managed.exists())

    def test_publication_failure_rolls_back_all_generated_targets(self):
        self.enable()
        original = runtime.atomic_json
        def fail_provenance(path, value):
            if str(path).endswith('.portal-owner.json'):
                raise OSError('synthetic write failure')
            return original(path, value)
        with mock.patch.object(runtime, 'atomic_json', side_effect=fail_provenance):
            with self.assertRaises(OSError):
                data_modules.publish(self.managed, [('baseUrl', {'USER': 1})], project='DEMO', stand_id='one',
                                     target_host='local', workspace=self.root)
        self.assertFalse((self.managed / 'DEMO/.local/one--baseUrl.yaml').exists())

    def test_template_rejects_unsafe_modules_and_binding_collisions(self):
        self.enable()
        good = copy.deepcopy(self.template)
        cases = [{}, {'../bad': good['data_modules']['users']}, {'users': dict(good['data_modules']['users'], argv=['-bad'])},
                 {'users': dict(good['data_modules']['users'], argv=['python', ''])},
                 {'users': dict(good['data_modules']['users'], format='a/b')},
                 {'users': dict(good['data_modules']['users'], service='missing')},
                 {'users': dict(good['data_modules']['users'], run_binding='missing')},
                 {'users': good['data_modules']['users'], 'other': good['data_modules']['users']}]
        for modules in cases:
            with self.subTest(modules=modules), self.assertRaises(stand.StandError):
                stand.validate_template(dict(good, data_modules=modules))


class WorkerControlTests(unittest.TestCase):
    setUp = worker_fixtures.WorkerTests.setUp
    finishes = worker_fixtures.WorkerTests.finishes

    def control_job(self, action='logs'):
        self.workspace.mkdir(parents=True, exist_ok=True)
        return {'id': 5, 'kind': 'stand-control', 'spec': {'schema_version': 1, 'stand': 'stand-one', 'project': 'DEMO',
                'target_host': 'local', 'action': action, 'lock': action in ('restart', 'start', 'stop', 'pause', 'resume'), 'parent_job_id': None}}

    def power_job(self, action='stop'):
        job = self.control_job(action)
        expected = {'stop': 'ready', 'start': 'stopped', 'pause': 'ready', 'resume': 'paused'}
        job['spec'].update(expected_status=expected[action], expected_build_id='build-one', restore_status='ready')
        return job

    def test_power_uses_fixed_control_and_requires_state_metadata(self):
        for action in ('start', 'stop', 'pause', 'resume'):
            with self.subTest(action=action):
                job = self.power_job(action)
                with mock.patch.object(runtime, 'control', return_value={'services': []}) as control:
                    self.assertEqual(self.worker.job(job), 0)
                self.assertEqual(control.call_args.kwargs['action'], action)
                self.assertEqual(self.finishes()[-1], {'status': 'done'})
                del job['spec']['expected_build_id']
                with mock.patch.object(runtime, 'control') as control:
                    self.assertEqual(self.worker.job(job), 2)
                control.assert_not_called()

    def test_cold_start_requests_recovery_only_if_not_cancelled(self):
        job = self.power_job('start')
        with mock.patch.object(runtime, 'control', return_value={'rebuild_required': True}):
            self.assertEqual(self.worker.job(job), 0)
        self.assertEqual(self.finishes()[-1], {'status': 'needs_rebuild'})

        def cancelled(*args, **kwargs):
            self.worker.cancelled = True
            return {'rebuild_required': True}
        with mock.patch.object(runtime, 'control', side_effect=cancelled):
            self.assertEqual(self.worker.job(job), 2)
        self.assertEqual(self.finishes()[-1]['status'], 'cancelled')

    def test_power_late_cancel_keeps_confirmed_result_but_lease_loss_never_finishes(self):
        def confirmed(*args, **kwargs):
            self.api.cancel = True
            self.worker.cancelled = True
            return {'services': []}
        for action in ('start', 'stop', 'pause', 'resume'):
            with self.subTest(action=action):
                self.api.cancel = False
                job = self.power_job(action)
                with mock.patch.object(runtime, 'control', side_effect=confirmed):
                    self.assertEqual(self.worker.job(job), 0)
                self.assertEqual(self.finishes()[-1], {'status': 'done'})
                self.api.cancel = False
                before = len(self.finishes())
                with mock.patch.object(runtime, 'control', side_effect=worker.LeaseLost('lost')):
                    with self.assertRaises(worker.LeaseLost):
                        self.worker.job(job)
                self.assertEqual(len(self.finishes()), before)

    def test_pause_resume_validate_metadata_accept_limited_and_respect_early_cancel(self):
        for action in ('pause', 'resume'):
            job = self.power_job(action)
            job['spec']['restore_status'] = 'limited'
            if action == 'pause':
                job['spec']['expected_status'] = 'limited'
            with mock.patch.object(runtime, 'control', return_value={'services': [{'service': 'api', 'state': 'running', 'health': 'unhealthy'}]}):
                self.assertEqual(self.worker.job(job), 0)
            self.assertEqual(self.finishes()[-1], {'status': 'done'})
            for field, value in [('lock', False), ('expected_status', 'stopped'), ('restore_status', 'failed'), ('expected_build_id', None)]:
                invalid = dict(job, spec=dict(job['spec'], **{field: value}))
                with self.subTest(action=action, field=field), mock.patch.object(runtime, 'control') as control:
                    self.assertEqual(self.worker.job(invalid), 2)
                    control.assert_not_called()
                    self.assertEqual(self.finishes()[-1]['status'], 'failed')
            self.api.cancel = True
            with mock.patch.object(runtime, 'control') as control:
                self.assertEqual(self.worker.job(job), 2)
            control.assert_not_called()
            self.assertEqual(self.finishes()[-1]['status'], 'cancelled')
            self.api.cancel = False

    def test_control_uses_normal_finish_and_sanitizes_sensitive_lines_urls_paths(self):
        job = self.control_job()
        text = 'safe log\npassword=do-not-publish\nsecret_token=value\nURL https://user:pass@example.test/a\nC:\\private\\file /etc/private/file\n'
        with mock.patch.object(runtime, 'control', return_value={'logs': [('api', text)]}):
            self.assertEqual(self.worker.job(job), 0)
        self.assertEqual(self.api.calls[-1][1], 'jobs/5/finish')
        self.assertEqual(self.finishes(), [{'status': 'done'}])
        logs = '\n'.join(value['text'] for _, path, value, _ in self.api.calls if path.endswith('/log'))
        for private in ('do-not-publish', 'secret_token', 'user:pass', 'C:\\private', '/etc/private'):
            self.assertNotIn(private, logs)
        self.assertIn('safe log', logs)

    def test_control_cancel_and_lease_loss_do_not_finish_as_success(self):
        job = self.control_job('status')
        with mock.patch.object(runtime, 'control', side_effect=worker.LeaseLost('lost')):
            with self.assertRaises(worker.LeaseLost):
                self.worker.job(job)
        self.assertEqual(self.finishes(), [])
        self.api.cancel = True
        with mock.patch.object(runtime, 'control') as control:
            self.assertEqual(self.worker.job(job), 2)
        control.assert_not_called()
        self.assertEqual(self.finishes(), [{'status': 'cancelled', 'message': 'worker: cancelled; containers/data retained'}])

    def test_managed_root_must_be_isolated_from_source_and_work_root(self):
        for path in (self.repo, self.config['work_root'], self.config['work_root'] / 'overlays', self.repo / 'overlays'):
            with self.subTest(path=path), self.assertRaises(stand.StandError):
                worker.validate_config(dict(self.raw_config, managed_run_overlays=str(path)))


if __name__ == '__main__':
    unittest.main()
