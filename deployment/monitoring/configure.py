"""Create an external monitoring installation; never start or modify services."""

import argparse
import configparser
import json
import os
from pathlib import Path
import re
import secrets
import urllib.parse

CHECKOUT = Path(__file__).resolve().parents[2]


def url(value, *, origin=False):
    parsed = urllib.parse.urlsplit(value)
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment
            or any(c.isspace() or c in '\\;\"\'' for c in value)):
        raise ValueError('Expected an HTTP(S) URL without credentials, query or whitespace')
    parsed.port  # Validate the port too.
    if origin and parsed.path not in {'', '/'}:
        raise ValueError('Portal origin must not have a path')
    return value.rstrip('/')


def create(directory, portal_url, portal_origin, grafana_url, *, token=None,
           retention='30d', retention_size='4GB', bind='127.0.0.1', port=13000,
           project='portal-monitoring', existing_prometheus_config=None):
    home = Path(directory).expanduser().resolve()
    checkout = CHECKOUT
    if home == checkout or checkout in home.parents:
        raise ValueError('Installation directory must be outside the checkout')
    portal_url, portal_origin, grafana_url = url(portal_url), url(portal_origin, origin=True), url(grafana_url)
    if not re.fullmatch(r'[1-9][0-9]*[smhdwy]', retention):
        raise ValueError('Invalid retention, example: 30d')
    if not re.fullmatch(r'[1-9][0-9]*(?:MB|GB|TB)', retention_size):
        raise ValueError('Invalid retention size, example: 4GB')
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', project):
        raise ValueError('Invalid compose project name')
    if not re.fullmatch(r'(?:[0-9]{1,3}\.){3}[0-9]{1,3}', bind) or not 1 <= port <= 65535:
        raise ValueError('Expected an IPv4 bind address and a valid port')
    if token is not None and (len(token) < 24 or not re.fullmatch(r'[A-Za-z0-9_.~-]+', token)):
        raise ValueError('Use a metrics token with at least 24 URL-safe characters')
    if any(c in str(home) for c in "\n\r'$#"):
        raise ValueError('Unsupported characters in installation path')
    original_bytes, existing_config = None, None
    if existing_prometheus_config is not None:
        try:
            import yaml
        except ImportError:
            raise ValueError('Existing YAML requires PyYAML; install requirements.txt first') from None
        original_bytes = Path(existing_prometheus_config).read_bytes()
        try:
            existing_config = yaml.safe_load(original_bytes.decode('utf-8-sig'))
        except yaml.YAMLError:
            raise ValueError('Invalid existing Prometheus YAML') from None
        if not isinstance(existing_config, dict) or not isinstance(existing_config.get('scrape_configs', []), list):
            raise ValueError('Existing Prometheus configuration must be a mapping with a scrape_configs list')
        if any(not isinstance(job, dict) for job in existing_config.get('scrape_configs', [])):
            raise ValueError('Existing scrape job must be a mapping')
    home.mkdir(parents=True, exist_ok=True)
    secret_dir = home / 'secrets'
    secret_dir.mkdir(mode=0o700, exist_ok=True)
    os.chmod(secret_dir, 0o700)
    for name in ('portal_metrics_token', 'grafana_admin_password', 'grafana_secret_key',
                 'grafana_details_password', 'grafana_details_key'):
        path = secret_dir / name
        value = token if name == 'portal_metrics_token' and token else secrets.token_urlsafe(36)
        if path.exists():
            if name == 'portal_metrics_token' and token and path.read_text().strip() != token:
                raise ValueError('Existing token differs; rotate the secret explicitly')
            continue
        # Directory is 0700; files must be readable by different container UIDs.
        path.write_text(value + '\n', encoding='utf-8')
        os.chmod(path, 0o644)

    parsed = urllib.parse.urlsplit(portal_url)
    prometheus = {
        'global': {'scrape_interval': '20s', 'evaluation_interval': '20s'},
        'scrape_configs': [
            {
                'job_name': 'portal-infrastructure',
                'scrape_interval': '20s',
                'honor_labels': False,
                'scheme': parsed.scheme,
                'metrics_path': parsed.path.rstrip('/') + '/api/infrastructure/metrics',
                'authorization': {'type': 'Bearer', 'credentials_file': '/run/secrets/portal_metrics_token'},
                'static_configs': [{'targets': [parsed.netloc]}],
                'scrape_timeout': '10s',
                'sample_limit': 100000,
                'label_limit': 20,
                'label_value_length_limit': 512,
            },
            {
                'job_name': 'optional-linux-exporters',
                'file_sd_configs': [{'files': ['/etc/prometheus/exporters.json'], 'refresh_interval': '30s'}],
                'scrape_timeout': '10s',
                'sample_limit': 100000,
            },
        ],
    }
    if existing_config is not None:
        # Preserve every original setting and non-managed job, including OTLP/storage.
        generated_jobs = prometheus['scrape_configs']
        jobs = [job for job in existing_config.get('scrape_configs', [])
                if job.get('job_name') != 'portal-infrastructure']
        jobs.append(generated_jobs[0])
        if not any(job.get('job_name') == 'optional-linux-exporters' for job in jobs):
            jobs.append(generated_jobs[1])
        existing_config['scrape_configs'] = jobs
        prometheus = existing_config
        backup = home / 'prometheus.original.yaml'
        if not backup.exists():
            backup.write_bytes(original_bytes)
    (home / 'prometheus.yaml').write_text(json.dumps(prometheus, indent=2) + '\n', encoding='utf-8')
    if not (home / 'exporters.json').exists():
        (home / 'exporters.json').write_text('[]\n', encoding='utf-8')

    ini = configparser.ConfigParser(interpolation=None)
    ini['server'] = {'root_url': grafana_url + '/',
                     'serve_from_sub_path': str(bool(urllib.parse.urlsplit(grafana_url).path)).lower()}
    ini['auth.anonymous'] = {'enabled': 'true', 'org_name': 'Main Org.', 'org_role': 'Viewer', 'hide_version': 'true'}
    ini['users'] = {'allow_sign_up': 'false', 'allow_org_create': 'false', 'viewers_can_edit': 'false'}
    ini['security'] = {
        'allow_embedding': 'true',
        'cookie_secure': str(grafana_url.startswith('https:')).lower(),
        'content_security_policy': 'true',
        # Grafana's INI reader treats unquoted semicolons as inline comments.
        # Keep frame-ancestors first as well as quoting the whole policy.
        'content_security_policy_template': (
            '"""' + "frame-ancestors 'self' " + portal_origin + "; "
            "script-src 'self' 'unsafe-eval' 'unsafe-inline' $NONCE; "
            "object-src 'none'; font-src 'self' data:; style-src 'self' 'unsafe-inline' blob:; "
            "img-src 'self' data: blob:; base-uri 'self'; connect-src 'self' ws: wss:; "
            "worker-src 'self' blob:" + '"""'
        ),
    }
    ini['analytics'] = {'reporting_enabled': 'false', 'check_for_updates': 'false', 'check_for_plugin_updates': 'false'}
    ini['dashboards'] = {'default_home_dashboard_path': '/var/lib/grafana/dashboards/overview.json'}
    with (home / 'grafana.ini').open('w', encoding='utf-8') as output:
        ini.write(output)
    env = {
        'MONITORING_HOME': home.as_posix(), 'MONITORING_PROJECT': project,
        'GRAFANA_BIND_ADDRESS': bind, 'GRAFANA_PORT': str(port),
        'METRICS_RETENTION': retention, 'METRICS_RETENTION_SIZE': retention_size,
    }
    (home / '.env').write_text(''.join(f"{k}='{v}'\n" for k, v in env.items()), encoding='utf-8')
    return home


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', required=True)
    parser.add_argument('--portal-url', required=True, help='Backend URL reachable from the Prometheus container')
    parser.add_argument('--portal-origin', required=True, help='Browser origin allowed to embed Grafana')
    parser.add_argument('--grafana-url', required=True, help='Browser URL, optionally including a subpath')
    parser.add_argument('--token-file', type=Path, help='Existing PORTAL_METRICS_TOKEN file; otherwise generate one')
    parser.add_argument('--retention', default='30d')
    parser.add_argument('--retention-size', default='4GB')
    parser.add_argument('--bind', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=13000)
    parser.add_argument('--project', default='portal-monitoring')
    parser.add_argument('--existing-prometheus-config', type=Path,
                        help='Preserve existing YAML settings/jobs and add the portal scrape job')
    args = parser.parse_args()
    try:
        token = args.token_file.read_text(encoding='utf-8').strip() if args.token_file else None
        home = create(args.directory, args.portal_url, args.portal_origin, args.grafana_url,
                      token=token, retention=args.retention, retention_size=args.retention_size,
                      bind=args.bind, port=args.port, project=args.project,
                      existing_prometheus_config=args.existing_prometheus_config)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(f'Configuration ready: {home}')
    print('Set backend PORTAL_METRICS_TOKEN to the contents of secrets/portal_metrics_token.')
    print('No service has been started or changed.')


if __name__ == '__main__':
    main()
