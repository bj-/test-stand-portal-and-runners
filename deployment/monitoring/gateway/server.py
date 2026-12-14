"""Read-only Prometheus API for the public host gauges; no dependencies."""

import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


METRICS = frozenset({
    'portal_host_cpu_percent',
    'portal_host_memory_used_bytes',
    'portal_host_memory_total_bytes',
    'portal_host_disk_free_bytes',
    'portal_host_disk_total_bytes',
    'portal_docker_candidates',
    'portal_docker_reclaimable_bytes',
    'portal_docker_build_cache_bytes',
    'portal_docker_build_cache_reclaimable_bytes',
    'portal_host_snapshot_timestamp_seconds',
    'portal_host_snapshot_complete',
    'portal_agent_up',
    'portal_scheduler_total',
    'portal_scheduler_enabled',
    'portal_scheduler_running',
    'portal_scheduler_failed',
    'portal_scheduler_offline',
    'portal_scheduler_oldest_success_age_seconds',
})
AGENT_METRIC = 'portal_agent_up'
AGENT_ALIAS = re.compile(r'[a-z0-9][a-z0-9_-]{0,62}')
PUBLIC_JOB = 'portal-infrastructure'
SELECTOR = re.compile(
    r'(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)'
    r'(?:\{(?P<filters>.*)\})?'
)
MATCHER = re.compile(
    r'\s*(?P<label>host|agent)\s*(?:=|=~)\s*(?P<value>"(?:[^"\\]|\\.)*")\s*(?:,|$)'
)
MAX_BODY = 16_384
MAX_RESPONSE = 8 * 1024 * 1024
UPSTREAM = os.environ.get('PROMETHEUS_URL', 'http://prometheus:9090').rstrip('/')


class Rejected(ValueError):
    pass


def selector(value):
    """Accept named public gauges; agent matchers belong only to portal_agent_up."""
    if len(value) > 512:
        raise Rejected()
    match = SELECTOR.fullmatch(value)
    if not match or match['name'] not in METRICS:
        raise Rejected()
    if match['filters'] is not None:
        filters, position, seen = match['filters'], 0, set()
        if not filters:
            raise Rejected()
        while position < len(filters):
            item = MATCHER.match(filters, position)
            if not item or item['label'] in seen:
                raise Rejected()
            if item['label'] == 'agent' and match['name'] != AGENT_METRIC:
                raise Rejected()
            label_value = json.loads(item['value'])
            if len(label_value) > 200 or any(ord(c) < 32 for c in label_value):
                raise Rejected()
            seen.add(item['label'])
            position = item.end()
    return value


def scoped_selector(value):
    """Pin the source job server-side; clients may only choose a public host gauge."""
    selector(value)
    name, opening, filters = value.partition('{')
    return name + '{job="' + PUBLIC_JOB + '"' + (',' + filters if opening else '}')


def number(value, minimum=0):
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise Rejected() from None
    if not math.isfinite(result) or result < minimum:
        raise Rejected()
    return result


def labels(value):
    """Discard unknown series; strip job, instance and all private labels."""
    if (not isinstance(value, dict) or value.get('__name__') not in METRICS
            or value.get('job') != PUBLIC_JOB):
        return None
    host = value.get('host')
    if not isinstance(host, str) or not host or len(host) > 256:
        return None
    clean = {'__name__': value['__name__'], 'host': host}
    if value['__name__'] == AGENT_METRIC:
        alias = value.get('agent')
        if not public_alias(alias):
            return None
        clean['agent'] = alias
    return clean


def public_alias(value):
    return isinstance(value, str) and AGENT_ALIAS.fullmatch(value) is not None


def sanitize_query(data):
    if not isinstance(data, dict) or data.get('resultType') not in {'vector', 'matrix'}:
        raise Rejected()
    key = 'value' if data['resultType'] == 'vector' else 'values'
    result = []
    for row in data.get('result', []):
        clean = labels(row.get('metric'))
        if clean is not None:
            # Prometheus sample arrays carry timestamps and values, no strings/labels.
            samples = [row[key]] if key == 'value' else row[key]
            for sample in samples:
                if len(sample) != 2:
                    raise Rejected()
                number(sample[0])
                float(sample[1])
            result.append({'metric': clean, key: row[key]})
    return {'resultType': data['resultType'], 'result': result}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise Rejected()


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def upstream(path, params):
    # Both path and parameter names are constants selected below, never a caller URL.
    url = UPSTREAM + path + '?' + urllib.parse.urlencode(params, doseq=True)
    with OPENER.open(url, timeout=10) as response:
        payload = response.read(MAX_RESPONSE + 1)
    if len(payload) > MAX_RESPONSE:
        raise Rejected()
    decoded = json.loads(payload)
    if decoded.get('status') != 'success':
        raise Rejected()
    return decoded['data']


def dispatch(path, params, fetch=upstream):
    def one(key, default=None):
        values = params.get(key, [])
        if len(values) > 1 or (not values and default is None):
            raise Rejected()
        return values[0] if values else default

    if path == '/api/v1/status/buildinfo':
        return {'version': '3.13.7'}
    if path == '/api/v1/labels':
        return ['__name__', 'host', 'agent']
    if path == '/api/v1/label/__name__/values':
        return sorted(METRICS)
    if path == '/api/v1/metadata':
        requested = one('metric', '')
        names = [requested] if requested in METRICS else ([] if requested else sorted(METRICS))
        return {name: [{'type': 'gauge', 'help': '', 'unit': ''}] for name in names}
    if path == '/api/v1/label/host/values':
        # Hosts with agent heartbeats may not have a Docker resource snapshot yet.
        values = fetch(path, {'match[]': [scoped_selector('portal_host_snapshot_timestamp_seconds'),
                                         scoped_selector(AGENT_METRIC)]})
        return sorted({v for v in values if isinstance(v, str) and 0 < len(v) <= 256})
    if path == '/api/v1/label/agent/values':
        # Ignore caller match[]; never discover agent-like labels on private metrics.
        values = fetch(path, {'match[]': scoped_selector(AGENT_METRIC)})
        return sorted({value for value in values if public_alias(value)})
    if path == '/api/v1/series':
        matches = params.get('match[]', [])
        if not matches or len(matches) > len(METRICS):
            raise Rejected()
        data = fetch(path, {'match[]': [scoped_selector(v) for v in matches]})
        return [clean for row in data if (clean := labels(row)) is not None]
    if path in {'/api/v1/query', '/api/v1/query_range'}:
        # Grafana's datasource health probe is answered locally, without TSDB access.
        if path == '/api/v1/query' and one('query') in {'1', '1+1'}:
            return {'resultType': 'scalar', 'result': [time.time(), '2' if one('query') == '1+1' else '1']}
        forwarded = {'query': scoped_selector(one('query')), 'timeout': '8s'}
        if path.endswith('query_range'):
            start, end = number(one('start')), number(one('end'))
            step_text = one('step')
            # Grafana sends seconds; accept a simple duration for curl too.
            step_match = re.fullmatch(r'([0-9]+(?:\.[0-9]+)?)([smhd]?)', step_text)
            if not step_match:
                raise Rejected()
            step = number(step_match[1], 0.001) * {'': 1, 's': 1, 'm': 60, 'h': 3600, 'd': 86400}[step_match[2]]
            if end < start or end - start > 366 * 86400 or (end - start) / step > 11000:
                raise Rejected()
            forwarded.update(start=start, end=end, step=step)
        elif 'time' in params:
            forwarded['time'] = number(one('time'))
        return sanitize_query(fetch(path, forwarded))
    raise Rejected()


class Handler(BaseHTTPRequestHandler):
    server_version = 'AggregateGateway'
    sys_version = ''

    def reply(self, status, payload):
        body = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def handle_api(self):
        if not self.server.slots.acquire(blocking=False):
            self.reply(429, {'status': 'error', 'error': 'Busy'})
            return
        try:
            if len(self.path) > MAX_BODY:
                raise Rejected()
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.scheme or parsed.netloc or parsed.fragment:
                raise Rejected()
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True, max_num_fields=32)
            if self.command == 'POST':
                if self.headers.get_content_type() != 'application/x-www-form-urlencoded':
                    raise Rejected()
                length = int(self.headers.get('Content-Length', '0'))
                if length < 0 or length > MAX_BODY:
                    raise Rejected()
                for key, values in urllib.parse.parse_qs(
                    self.rfile.read(length).decode('utf-8'), keep_blank_values=True, max_num_fields=32
                ).items():
                    params.setdefault(key, []).extend(values)
            if parsed.path == '/healthz':
                self.reply(200, {'status': 'ok'})
            else:
                self.reply(200, {'status': 'success', 'data': dispatch(parsed.path, params)})
        except (ValueError, KeyError, TypeError, OverflowError):
            self.reply(400, {'status': 'error', 'errorType': 'bad_data', 'error': 'Unsupported aggregate request'})
        except (urllib.error.URLError, TimeoutError, OSError):
            self.reply(503, {'status': 'error', 'errorType': 'unavailable', 'error': 'Metrics unavailable'})
        finally:
            self.server.slots.release()

    do_GET = handle_api
    do_POST = handle_api

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, format, *args):
        # Do not log query parameters, host IDs or upstream error details.
        pass


if __name__ == '__main__':
    server = ThreadingHTTPServer(('0.0.0.0', 8080), Handler)
    server.daemon_threads = True
    server.slots = threading.BoundedSemaphore(16)
    server.serve_forever()
