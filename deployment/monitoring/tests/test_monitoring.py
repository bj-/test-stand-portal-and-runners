import configparser
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gateway = load('gateway', ROOT / 'gateway/server.py')
configure = load('configure', ROOT / 'configure.py')


class GatewayTests(unittest.TestCase):
    def test_scheduler_dashboard_is_aggregate_only(self):
        dashboard = json.loads((ROOT / 'grafana/dashboards/scheduler.json').read_text(encoding='utf-8'))
        queries = {target['expr'] for panel in dashboard['panels'] for target in panel['targets']}
        self.assertEqual(queries, {m for m in gateway.METRICS if m.startswith('portal_scheduler_')})
        for query in queries:
            self.assertEqual(gateway.scoped_selector(query), query + '{job="portal-infrastructure"}')
            self.assertEqual(gateway.labels({'__name__': query, 'host': 'portal', 'task': 'private',
                                             'job': 'portal-infrastructure'}),
                             {'__name__': query, 'host': 'portal'})
        with self.assertRaises(gateway.Rejected):
            gateway.selector('portal_scheduler_failed{task="any"}')

    def test_every_dashboard_query_is_supported_after_variable_expansion(self):
        dashboard = json.loads((ROOT / 'grafana/dashboards/overview.json').read_text(encoding='utf-8'))
        self.assertEqual(dashboard['uid'], 'portal-overview')
        self.assertEqual(dashboard['timezone'], 'browser')
        self.assertEqual([p['id'] for p in dashboard['panels'][:4]], [1, 2, 3, 4])
        for panel in dashboard['panels']:
            for target in panel['targets']:
                gateway.selector(target['expr'].replace('$host', 'server-1'))

    def test_all_approved_metrics_and_escaped_host(self):
        self.assertEqual(len(gateway.METRICS), 18)
        for metric in gateway.METRICS:
            self.assertEqual(gateway.selector(metric), metric)
        gateway.selector('portal_host_cpu_percent{host=~"server\\\\.1|server-2"}')

    def test_build_cache_has_its_own_panel_and_public_gauges(self):
        dashboard = json.loads((ROOT / 'grafana/dashboards/overview.json').read_text(encoding='utf-8'))
        panels = {panel['id']: panel for panel in dashboard['panels']}
        self.assertEqual({target['expr'] for target in panels[7]['targets']}, {
            'portal_docker_build_cache_bytes{host=~"$host"}',
            'portal_docker_build_cache_reclaimable_bytes{host=~"$host"}',
        })
        self.assertEqual(panels[7]['fieldConfig']['defaults']['unit'], 'bytes')
        self.assertFalse(any('build_cache' in target['expr'] for target in panels[4]['targets']))

    def test_rejects_private_names_scrape_names_arbitrary_promql_and_extra_labels(self):
        for expression in (
            'up', 'scrape_duration_seconds', 'prometheus_build_info',
            'portal_container_cpu_percent', 'portal_container_memory_used_bytes',
            '{__name__=~".+"}', 'portal_host_cpu_percent or up',
            'label_replace(portal_host_cpu_percent,"x","y","host",".*")',
            'portal_host_cpu_percent{job=~".*"}',
            'portal_host_cpu_percent{host=~".*",project="private"}',
            'portal_host_cpu_percent{host=~".*"} offset 1h',
            'portal_host_cpu_percent[1d]', 'portal_host_cpu_percent @ 0',
            'sum(portal_host_cpu_percent)',
            'portal_host_cpu_percent{host="x\\nsecret"}',
            'portal_host_cpu_percent{host="x"} #',
            'portal_host_cpu_percent\n',
        ):
            with self.subTest(expression=expression), self.assertRaises((gateway.Rejected, ValueError)):
                gateway.selector(expression)

    def test_strips_labels_and_rejects_unapproved_series_in_response(self):
        result = gateway.sanitize_query({'resultType': 'vector', 'result': [
            {'metric': {'__name__': 'portal_host_cpu_percent', 'host': 'host-1',
                        'job': 'portal-infrastructure', 'instance': 'secret:9090', 'project': 'private'}, 'value': [1, '12']},
            {'metric': {'__name__': 'portal_host_cpu_percent', 'host': 'host-1', 'job': 'another-source'}, 'value': [1, '99']},
            {'metric': {'__name__': 'up', 'host': 'host-1'}, 'value': [1, '1']},
            {'metric': {'__name__': 'portal_host_cpu_percent', 'project': 'private'}, 'value': [1, '1']},
        ]})
        self.assertEqual(result['result'], [
            {'metric': {'__name__': 'portal_host_cpu_percent', 'host': 'host-1'}, 'value': [1, '12']}
        ])

    def test_range_samples_and_missing_data(self):
        self.assertEqual(gateway.sanitize_query({'resultType': 'matrix', 'result': []}),
                         {'resultType': 'matrix', 'result': []})
        result = gateway.sanitize_query({'resultType': 'matrix', 'result': [
            {'metric': {'__name__': 'portal_host_cpu_percent', 'host': 'h', 'job': 'portal-infrastructure', 'instance': 'secret'},
             'values': [[1, 'NaN'], [2, '12.5']]}
        ]})
        self.assertEqual(set(result['result'][0]['metric']), {'__name__', 'host'})

    def test_no_upstream_requests_for_discovery_of_names_labels_metadata(self):
        def forbidden(*args):
            self.fail('Unexpected upstream request')
        self.assertEqual(gateway.dispatch('/api/v1/labels', {}, forbidden), ['__name__', 'host', 'agent'])
        self.assertEqual(set(gateway.dispatch('/api/v1/label/__name__/values', {}, forbidden)), gateway.METRICS)
        self.assertEqual(set(gateway.dispatch('/api/v1/metadata', {}, forbidden)), gateway.METRICS)
        self.assertEqual(gateway.dispatch('/api/v1/metadata', {'metric': ['up']}, forbidden), {})

    def test_host_values_always_use_approved_match(self):
        calls = []
        def fetch(path, params):
            calls.append((path, params))
            return ['host-a', 'host-a', 'host-b']
        self.assertEqual(gateway.dispatch('/api/v1/label/host/values', {'match[]': ['up']}, fetch), ['host-a', 'host-b'])
        self.assertEqual(calls[0][1], {'match[]': [
            'portal_host_snapshot_timestamp_seconds{job="portal-infrastructure"}',
            'portal_agent_up{job="portal-infrastructure"}',
        ]})

    def test_agent_timeline_preserves_old_panel_ids_and_has_public_legend(self):
        dashboard = json.loads((ROOT / 'grafana/dashboards/overview.json').read_text(encoding='utf-8'))
        panels = {panel['id']: panel for panel in dashboard['panels']}
        self.assertEqual(len(panels), len(dashboard['panels']))
        self.assertEqual(panels[6]['targets'][0]['expr'], 'portal_host_snapshot_complete{host=~"$host"}')
        self.assertEqual(panels[8]['type'], 'state-timeline')
        self.assertEqual(panels[8]['targets'][0]['expr'], 'portal_agent_up{host=~"$host"}')
        self.assertEqual(panels[8]['targets'][0]['legendFormat'], '{{host}} / {{agent}}')
        self.assertFalse(panels[8]['fieldConfig']['defaults']['custom']['spanNulls'])
        self.assertIn('отсутствие измерений', panels[8]['description'])
        mappings = panels[8]['fieldConfig']['defaults']['mappings'][0]['options']
        self.assertEqual(mappings['0']['text'], 'Недоступен')
        self.assertEqual(mappings['1']['text'], 'Доступен')

    def test_agent_selectors_allow_only_host_and_agent_with_fixed_source_job(self):
        for query in ('portal_agent_up', 'portal_agent_up{host="host-1"}',
                      'portal_agent_up{agent="agent-newman"}',
                      'portal_agent_up{host=~"host-.*",agent=~"agent-.*"}',
                      'portal_agent_up{agent="runner",host="host-1"}'):
            with self.subTest(query=query):
                self.assertEqual(gateway.selector(query), query)
                self.assertIn('job="portal-infrastructure"', gateway.scoped_selector(query))
        for query in ('portal_agent_up{job="other"}', 'portal_agent_up{container="private"}',
                      'portal_agent_up{agent="a",agent="b"}', 'portal_agent_up{host="a",host="b"}',
                      'portal_agent_up{agent="a"} or up', 'portal_agent_up{agent="a",project="private"}',
                      'portal_host_cpu_percent{agent="runner"}', 'portal_agent_up{}',
                      'portal_agent_up{agent="a" host="h"}', 'portal_agent_up{agent="a\\nprivate"}'):
            with self.subTest(query=query), self.assertRaises(ValueError):
                gateway.selector(query)

    def test_agent_rows_keep_only_public_alias_host_and_name(self):
        def row(name='portal_agent_up', alias='agent-newman', job='portal-infrastructure'):
            return {'__name__': name, 'host': 'h', 'agent': alias, 'job': job,
                    'container': 'private-container', 'instance': 'private:8080',
                    'project': 'private-project', 'run': 'private-run'}
        clean = gateway.labels(row())
        self.assertEqual(clean, {'__name__': 'portal_agent_up', 'host': 'h', 'agent': 'agent-newman'})
        self.assertNotIn('agent', gateway.labels(row(name='portal_host_cpu_percent')))
        self.assertIsNone(gateway.labels(row(job='another-source')))
        for alias in ('', None, 'Private Runner', 'runner.example', 'UpperCase', '../private',
                      'a' * 64, 'agent\nsecret'):
            with self.subTest(alias=alias):
                self.assertIsNone(gateway.labels(row(alias=alias)))
        self.assertEqual(gateway.labels(row(alias='a' * 63))['agent'], 'a' * 63)
        value = row()
        value.pop('agent')
        self.assertIsNone(gateway.labels(value))

    def test_agent_discovery_cannot_use_private_matchers_or_names(self):
        calls = []
        def fetch(path, params):
            calls.append((path, params))
            return ['runner', 'runner', 'agent-newman', 'private/name', 'Upper', '', 'a' * 64]
        result = gateway.dispatch('/api/v1/label/agent/values',
                                  {'match[]': ['portal_container_cpu_percent'], 'url': ['http://private']}, fetch)
        self.assertEqual(result, ['agent-newman', 'runner'])
        self.assertEqual(calls, [('/api/v1/label/agent/values',
                                 {'match[]': 'portal_agent_up{job="portal-infrastructure"}'})])

    def test_agent_history_values_and_missing_data_are_preserved_without_inventing_rows(self):
        data = {'resultType': 'matrix', 'result': [
            {'metric': {'__name__': 'portal_agent_up', 'host': 'h', 'agent': 'runner',
                        'job': 'portal-infrastructure', 'container': 'private'},
             'values': [[1, '1'], [2, '0'], [5, '1']]},
        ]}
        def fetch(path, params):
            self.assertEqual(params['query'], 'portal_agent_up{job="portal-infrastructure",host="h"}')
            return data
        result = gateway.dispatch('/api/v1/query_range', {
            'query': ['portal_agent_up{host="h"}'], 'start': ['1'], 'end': ['5'], 'step': ['1']}, fetch)
        self.assertEqual(result['result'][0]['values'], [[1, '1'], [2, '0'], [5, '1']])
        self.assertEqual(set(result['result'][0]['metric']), {'__name__', 'host', 'agent'})
        self.assertEqual(gateway.sanitize_query({'resultType': 'matrix', 'result': []})['result'], [])

    def test_agent_series_discovery_preserves_alias_but_drops_other_jobs_and_private_labels(self):
        def fetch(path, params):
            self.assertEqual(params, {'match[]': ['portal_agent_up{job="portal-infrastructure",agent="runner"}']})
            return [{'__name__': 'portal_agent_up', 'host': 'h', 'agent': 'runner',
                     'job': 'portal-infrastructure', 'container': 'private'},
                    {'__name__': 'portal_agent_up', 'host': 'h', 'agent': 'other', 'job': 'private-job'}]
        result = gateway.dispatch('/api/v1/series', {'match[]': ['portal_agent_up{agent="runner"}']}, fetch)
        self.assertEqual(result, [{'__name__': 'portal_agent_up', 'host': 'h', 'agent': 'runner'}])

    def test_series_cannot_discover_private_or_scrape_labels(self):
        def fetch(path, params):
            self.assertEqual(params, {'match[]': ['portal_host_cpu_percent{job="portal-infrastructure"}']})
            return [{'__name__': 'portal_host_cpu_percent', 'host': 'h', 'job': 'portal-infrastructure'},
                    {'__name__': 'portal_host_cpu_percent', 'host': 'other', 'job': 'another-source'},
                    {'__name__': 'portal_container_cpu_percent', 'host': 'h'}]
        self.assertEqual(gateway.dispatch('/api/v1/series', {'match[]': ['portal_host_cpu_percent']}, fetch),
                         [{'__name__': 'portal_host_cpu_percent', 'host': 'h'}])
        for match in ('{__name__=~".*"}', 'up', 'portal_container_cpu_percent'):
            with self.assertRaises(gateway.Rejected):
                gateway.dispatch('/api/v1/series', {'match[]': [match]}, fetch)

    def test_query_forwards_only_controlled_parameters(self):
        calls = []
        def fetch(path, params):
            calls.append((path, params))
            return {'resultType': 'matrix', 'result': []}
        gateway.dispatch('/api/v1/query_range', {'query': ['portal_host_cpu_percent{host=~".*"}'],
                         'start': ['1'], 'end': ['100'], 'step': ['20s'],
                         'url': ['http://secret/'], 'match[]': ['up'], 'timeout': ['9999s']}, fetch)
        self.assertEqual(calls[0][1], {'query': 'portal_host_cpu_percent{job="portal-infrastructure",host=~".*"}',
                                     'start': 1.0, 'end': 100.0, 'step': 20.0, 'timeout': '8s'})

    def test_instant_query_is_pinned_to_portal_job(self):
        calls = []
        def fetch(path, params):
            calls.append(params)
            return {'resultType': 'vector', 'result': []}
        gateway.dispatch('/api/v1/query', {'query': ['portal_docker_build_cache_bytes']}, fetch)
        self.assertEqual(calls[0]['query'], 'portal_docker_build_cache_bytes{job="portal-infrastructure"}')
        for value in ('portal_host_cpu_percent{job="other"}', 'portal_host_cpu_percent{host="h",job="other"}'):
            with self.assertRaises(gateway.Rejected):
                gateway.scoped_selector(value)

    def test_query_limits_and_ambiguous_parameters(self):
        base = {'query': ['portal_host_cpu_percent'], 'start': ['1'], 'end': ['100'], 'step': ['20']}
        for update in ({'step': ['0']}, {'end': ['NaN']}, {'step': ['0.001']},
                       {'start': ['200']}, {'query': ['up', 'portal_host_cpu_percent']},
                       {'end': [str(400 * 86400)]}):
            with self.subTest(update=update), self.assertRaises(gateway.Rejected):
                gateway.dispatch('/api/v1/query_range', base | update)

    def test_grafana_health_probe_is_local(self):
        def forbidden(*args):
            self.fail('Unexpected upstream request')
        response = gateway.dispatch('/api/v1/query', {'query': ['1+1']}, forbidden)
        self.assertEqual(response['resultType'], 'scalar')
        self.assertEqual(response['result'][1], '2')

    def test_denies_every_other_endpoint(self):
        for path in ('/metrics', '/federate', '/api/v1/targets', '/api/v1/rules', '/api/v1/alerts',
                     '/api/v1/admin/tsdb/delete_series', '/-/reload', '/api/v1/label/project/values',
                     'http://prometheus:9090/api/v1/query', '/api/v1/query/../targets'):
            with self.subTest(path=path), self.assertRaises(gateway.Rejected):
                gateway.dispatch(path, {})


class ConfigurationTests(unittest.TestCase):
    def test_configuration_preserves_secrets_and_exporter_targets(self):
        with tempfile.TemporaryDirectory(prefix='.scratch-', dir=ROOT) as directory:
            home = Path(directory) / 'installation'
            # The test installation stays in its disposable, workspace-local fixture.
            with patch.object(configure, 'CHECKOUT', Path(directory) / 'checkout'):
                configure.create(home, 'http://host.docker.internal:18080/base', 'https://portal.example',
                                 'https://charts.example/grafana', token='a' * 48)
                token = (home / 'secrets/portal_metrics_token').read_text()
                admin = (home / 'secrets/grafana_admin_password').read_text()
                (home / 'exporters.json').write_text('[{"targets": ["node-exporter:9100"]}]')
                configure.create(home, 'http://host.docker.internal:18080/base', 'https://portal.example',
                                 'https://charts.example/grafana', token='a' * 48)
                self.assertEqual((home / 'secrets/portal_metrics_token').read_text(), token)
                self.assertEqual((home / 'secrets/grafana_admin_password').read_text(), admin)
                self.assertIn('node-exporter:9100', (home / 'exporters.json').read_text())
            prometheus = json.loads((home / 'prometheus.yaml').read_text())
            scrape = prometheus['scrape_configs'][0]
            self.assertEqual(scrape['metrics_path'], '/base/api/infrastructure/metrics')
            self.assertEqual(scrape['authorization']['credentials_file'], '/run/secrets/portal_metrics_token')
            self.assertFalse(scrape['honor_labels'])
            self.assertNotIn('a' * 48, (home / 'prometheus.yaml').read_text())
            ini = configparser.ConfigParser(interpolation=None)
            ini.read(home / 'grafana.ini')
            self.assertEqual(ini['auth.anonymous']['org_role'], 'Viewer')
            self.assertIn("frame-ancestors 'self' https://portal.example", ini['security']['content_security_policy_template'])
            policy = ini['security']['content_security_policy_template']
            self.assertTrue(policy.startswith('"""frame-ancestors ') and policy.endswith('"""'))
            self.assertIn("worker-src 'self' blob:", policy)
            self.assertEqual(ini['server']['serve_from_sub_path'], 'true')

    def test_refuses_in_checkout_runtime_data(self):
        with self.assertRaises(ValueError):
            configure.create(ROOT / 'data', 'http://backend:8000', 'http://portal', 'http://grafana')

    def test_rejects_urls_with_credentials_query_and_csp_injection(self):
        for value in ('http://user:pass@backend', 'http://portal?x=1', 'http://portal;frame-src',
                      'https://portal\r\nX-Test: injected', 'file:///private', 'http://portal/#fragment'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                configure.url(value)

    def test_origin_cannot_have_subpath(self):
        with self.assertRaises(ValueError):
            configure.url('https://portal/path', origin=True)

    def test_existing_prometheus_settings_and_jobs_survive_repeated_merge(self):
        import yaml
        with tempfile.TemporaryDirectory(prefix='.scratch-', dir=ROOT) as directory:
            home = Path(directory) / 'installation'
            original = Path(directory) / 'original.yaml'
            original.write_text('global:\n  scrape_interval: 15s\nstorage:\n  tsdb:\n    out_of_order_time_window: 30m\n'
                                'otlp:\n  promote_resource_attributes: [engine, run_id, environment]\n'
                                'remote_write:\n  - url: http://receiver.example/api/v1/write\n'
                                'scrape_configs:\n  - job_name: existing-job\n    static_configs:\n'
                                '      - targets: [localhost:9090]\n', encoding='utf-8')
            before = original.read_bytes()
            with patch.object(configure, 'CHECKOUT', Path(directory) / 'checkout'):
                configure.create(home, 'http://portal:8080', 'https://portal.example', 'https://charts.example',
                                 existing_prometheus_config=original)
                configure.create(home, 'http://portal:8080', 'https://portal.example', 'https://charts.example',
                                 existing_prometheus_config=home / 'prometheus.yaml')
            result = json.loads((home / 'prometheus.yaml').read_text())
            original_data = yaml.safe_load(before)
            for key in ('global', 'storage', 'otlp', 'remote_write'):
                self.assertEqual(result[key], original_data[key])
            jobs = result['scrape_configs']
            self.assertEqual(jobs[0], original_data['scrape_configs'][0])
            self.assertEqual(sum(job['job_name'] == 'portal-infrastructure' for job in jobs), 1)
            self.assertEqual(sum(job['job_name'] == 'optional-linux-exporters' for job in jobs), 1)
            self.assertEqual((home / 'prometheus.original.yaml').read_bytes(), before)
            self.assertEqual(original.read_bytes(), before)


@unittest.skipUnless(shutil.which('docker'), 'Docker CLI unavailable; gateway/configuration tests still run')
class ComposeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        probe = subprocess.run(['docker', 'compose', 'version'], capture_output=True, text=True)
        if probe.returncode:
            raise unittest.SkipTest('Docker Compose unavailable')

    def model(self, exporters=False, portal=False, observability=False, missing_portal_network=False):
        with tempfile.TemporaryDirectory(prefix='.scratch-', dir=ROOT) as directory:
            home = Path(directory) / 'installation'
            with patch.object(configure, 'CHECKOUT', Path(directory) / 'checkout'):
                configure.create(home, 'http://host.docker.internal:18080', 'https://portal.example', 'https://charts.example')
            env = dict(os.environ)
            env.pop('PORTAL_NETWORK', None)
            env['OBS_ADMIN_PASSWORD'] = 'fixture-only-not-a-live-password'
            if portal and not missing_portal_network:
                env['PORTAL_NETWORK'] = 'portal-stack_default'
            command = ['docker', 'compose', '--env-file', str(home / '.env')]
            if observability:
                command += ['-f', str(ROOT.parents[1] / 'observability/compose.yaml'),
                            '-f', str(ROOT / 'observability.compose.yaml')]
            else:
                command += ['-f', str(ROOT / 'compose.yaml'), '--profile', 'details']
            if exporters:
                command += ['-f', str(ROOT / 'linux-exporters.compose.yaml'), '--profile', 'linux-exporters']
            if portal:
                command += ['-f', str(ROOT / 'portal-network.compose.yaml')]
            result = subprocess.run(command + ['config', '--format', 'json'], capture_output=True, text=True, env=env)
            if missing_portal_network:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('PORTAL_NETWORK', result.stderr)
                return
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

    def test_public_network_and_sources_are_isolated(self):
        model = self.model()
        services = model['services']
        self.assertEqual(set(services['grafana']['networks']), {'overview'})
        self.assertEqual(set(services['grafana-details']['networks']), {'private'})
        self.assertEqual(services['grafana-details']['environment']['GF_AUTH_ANONYMOUS_ENABLED'], 'false')
        self.assertTrue(model['networks']['private']['internal'])
        for name in ('prometheus', 'aggregate-gateway'):
            self.assertFalse(services[name].get('ports'))
        self.assertEqual(services['grafana']['ports'][0]['host_ip'], '127.0.0.1')
        self.assertNotIn('prometheus', services['grafana']['environment'])
        self.assertEqual(services['aggregate-gateway']['cap_drop'], ['ALL'])
        # Public provisioning must contain no private URL/source or credentials.
        provisioning = ''.join(path.read_text() for path in (ROOT / 'grafana/public-provisioning').rglob('*.yaml'))
        self.assertNotIn('http://prometheus:', provisioning)
        self.assertNotIn('portal-private-source', provisioning)
        self.assertIn('http://aggregate-gateway:8080', provisioning)

    def test_linux_overlay_has_no_public_exporter_ports(self):
        services = self.model(exporters=True)['services']
        for name in ('node-exporter', 'cadvisor'):
            self.assertFalse(services[name].get('ports'))
            self.assertEqual(set(services[name]['networks']), {'private'})
        self.assertTrue(services['cadvisor']['privileged'])

    def test_only_prometheus_joins_existing_portal_network(self):
        model = self.model(portal=True)
        self.assertEqual(model['networks']['portal']['name'], 'portal-stack_default')
        self.assertTrue(model['networks']['portal']['external'])
        for name, service in model['services'].items():
            self.assertEqual('portal' in service['networks'], name == 'prometheus')
        self.assertEqual(set(model['services']['prometheus']['networks']), {'private', 'scrape', 'portal'})

    def test_portal_overlay_requires_explicit_network_name(self):
        self.model(portal=True, missing_portal_network=True)

    def test_observability_reuses_tsdb_and_preserves_load_log_pipeline(self):
        model = self.model(observability=True, portal=True)
        services = model['services']
        self.assertEqual(set(services), {'grafana', 'prometheus', 'loki', 'alloy', 'aggregate-gateway', 'grafana-overview'})
        self.assertIn('--web.enable-otlp-receiver', services['prometheus']['command'])
        self.assertIn('--web.enable-remote-write-receiver', services['prometheus']['command'])
        self.assertEqual(services['grafana']['environment']['GF_AUTH_ANONYMOUS_ENABLED'], 'false')
        self.assertEqual(set(services['grafana-overview']['networks']), {'overview'})
        self.assertEqual(set(services['aggregate-gateway']['networks']), {'overview', 'private'})
        self.assertEqual(set(services['prometheus']['networks']), {'default', 'private', 'portal'})
        self.assertFalse(services['prometheus'].get('ports'))
        volumes = {item['target']: item for item in services['prometheus']['volumes']}
        self.assertEqual(volumes['/prometheus']['source'], 'prometheus-data')
        self.assertTrue(volumes['/etc/prometheus/prometheus.yaml']['source'].endswith('installation/prometheus.yaml'))
        self.assertEqual(sum(key == 'prometheus-data' for key in model['volumes']), 1)
        for name, service in services.items():
            self.assertEqual('portal' in service['networks'], name == 'prometheus')

    def test_observability_can_collect_optional_linux_exporters(self):
        model = self.model(observability=True, exporters=True, portal=True)
        services = model['services']
        for name in ('node-exporter', 'cadvisor'):
            self.assertEqual(set(services[name]['networks']), {'private'})
            self.assertFalse(services[name].get('ports'))
        self.assertIn('private', services['prometheus']['networks'])
        self.assertEqual(set(services['grafana-overview']['networks']), {'overview'})


if __name__ == '__main__':
    unittest.main()
