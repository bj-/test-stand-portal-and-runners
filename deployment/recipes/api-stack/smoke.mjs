// Read-only declarative checks. Application login, SQL fixtures and mutations stay external.
import {randomUUID, createHash} from 'node:crypto';
import {request as httpRequest} from 'node:http';
import {request as httpsRequest} from 'node:https';
import {mkdirSync, readFileSync, writeFileSync, copyFileSync} from 'node:fs';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {readJson} from './config.mjs';

const output = process.env.OUTPUT_DIR || '/results';
mkdirSync(`${output}/allure-results`, {recursive: true});
const results = [];
function read(check) {
  return new Promise((resolve, reject) => {
    const url = new URL(check.url);
    if (!['http:', 'https:'].includes(url.protocol)) throw new Error('Unsupported smoke protocol');
    const transport = url.protocol === 'https:' ? httpsRequest : httpRequest;
    const req = transport(url, {method: 'GET', timeout: 10000, ...(check.caFile ? {ca: readFileSync(check.caFile)} : {})}, res => {
      const chunks = [];
      let size = 0;
      res.on('data', chunk => { size += chunk.length; if (size > 2e6) req.destroy(new Error('Response too large')); else chunks.push(chunk); });
      res.on('error', reject);
      res.on('aborted', () => reject(new Error('Response interrupted')));
      res.on('end', () => resolve({status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks).toString('utf8')}));
    });
    req.on('error', () => reject(new Error('Smoke request failed')));
    req.on('timeout', () => req.destroy(new Error('Request timed out')));
    req.end();
  });
}
try {
  const config = readJson(process.env.SMOKE_CONFIG || '/config/smoke.json');
  if (!Array.isArray(config.checks) || !config.checks.length) throw new Error('No smoke checks configured');
  for (const check of config.checks) {
    const start = Date.now();
    let failure;
    try {
      const response = await read(check);
      if (response.status !== (check.status ?? 200)) throw new Error('Unexpected HTTP status');
      if (check.contentType && !(response.headers['content-type'] || '').includes(check.contentType)) throw new Error('Unexpected content type');
      if (check.contains && !response.body.includes(check.contains)) throw new Error('Expected response content missing');
      if (check.openApi) {
        const document = JSON.parse(response.body);
        if (!document.openapi || !document.info?.version || !Object.keys(document.paths || {}).length) throw new Error('Invalid OpenAPI document');
      }
    } catch (error) { failure = error.message; }
    const uuid = randomUUID(), name = check.name || `check-${results.length + 1}`;
    const result = {uuid, name: failure ? `❔ не разобрано · ${name}` : name, fullName: `api-stack.${name}`,
      historyId: createHash('sha256').update(name).digest('hex'), status: failure ? 'failed' : 'passed',
      stage: 'finished', start, stop: Date.now(), labels: [{name: 'suite', value: 'API stack smoke'},
        {name: 'severity', value: 'normal'}, {name: 'tag', value: 'priority:P1'}],
      ...(failure ? {statusDetails: {message: failure}} : {})};
    writeFileSync(`${output}/allure-results/${uuid}-result.json`, JSON.stringify(result, null, 2));
    results.push({name, status: result.status, ...(failure ? {message: failure} : {})});
    console.log(`${result.status}: ${name}`);
  }
} catch {
  results.push({name: 'Configuration', status: 'broken', message: 'Unable to load smoke configuration'});
  const uuid = randomUUID();
  writeFileSync(`${output}/allure-results/${uuid}-result.json`, JSON.stringify({uuid, name: '🧪 дефект теста · Configuration', status: 'broken', stage: 'finished'}));
}
const failures = results.filter(item => item.status !== 'passed').length;
writeFileSync(`${output}/results.json`, JSON.stringify({failures, tests: results}, null, 2));
writeFileSync(`${output}/report.md`, `# API stack smoke\n\n${results.length - failures}/${results.length} проверок прошли.\n\n` +
  results.map(item => `- ${item.status}: ${item.name}`).join('\n') + '\n\nПадения требуют разбора. Секреты и тела ответов не включены.\n');
const generated = spawnSync('allure', ['generate', `${output}/allure-results`, '--config', fileURLToPath(new URL('./allurerc.json', import.meta.url)),
  '--output', `${output}/html`], {stdio: 'inherit', shell: process.platform === 'win32'});
if (generated.error || generated.status !== 0) process.exit(2);
copyFileSync(`${output}/html/index.html`, `${output}/allure-report.html`);
process.exit(failures ? 1 : 0);
