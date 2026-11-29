// Generic Portal data module: resolve only explicitly declared environment references.
import {readFileSync, writeFileSync} from 'node:fs';
import {parseEnvironment, readJson} from './config.mjs';
const input = readJson(process.env.PORTAL_DATA_INPUT);
const config = readJson(process.env.TEST_DATA_CONFIG || '/config/test-data.json');
if (input.format !== config.format) throw new Error('Unsupported data format');
const secrets = parseEnvironment(readFileSync(process.env.RUNTIME_ENV || '/stand-secrets/runtime.env', 'utf8'));
const environment = {...(config.environment || {})};
for (const [target, source] of Object.entries(config.secretEnvironment || {})) {
  if (!Object.hasOwn(secrets, source)) throw new Error('Missing generated value');
  environment[target] = secrets[source];
}
const ca_pem = config.caFile ? readFileSync(config.caFile, 'utf8') : undefined;
writeFileSync(process.env.PORTAL_DATA_OUTPUT, JSON.stringify({ok: true, environment, ...(ca_pem ? {ca_pem} : {})}), {mode: 0o600});
