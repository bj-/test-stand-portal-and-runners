import http from 'k6/http';
import {sleep} from 'k6';
import {Rate} from 'k6/metrics';

const config = JSON.parse(__ENV.RUN_OPTIONS);
const errors = new Rate('health_errors');
export const options = {
  scenarios: {health: {
    executor: 'ramping-vus', startVUs: 0,
    stages: [{duration: '2s', target: config.vus},
      {duration: `${config.duration_seconds - 2}s`, target: config.vus}],
    gracefulRampDown: '0s', gracefulStop: '0s',
  }},
  maxRedirects: 0,
  discardResponseBodies: true,
  summaryTrendStats: ['avg', 'min', 'max', 'p(95)'],
  tags: {run_id: __ENV.RUN_ID, application: `stand-${__ENV.RUN_ID}`},
};

export default function () {
  sleep(1);
  const response = http.get(`${__ENV.RUN_TARGET}/health`, {
    redirects: 0, timeout: '3s', tags: {name: 'GET /health'},
  });
  errors.add(response.status !== 200);
}

export function handleSummary(data) {
  return {[`${__ENV.RUN_OUTPUT}/summary.json`]: JSON.stringify(data, null, 2)};
}
