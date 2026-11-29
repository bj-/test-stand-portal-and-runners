import {existsSync, readFileSync, writeFileSync, unlinkSync} from 'node:fs';
import {spawn} from 'node:child_process';
import {parseEnvironment, readJson, positiveInteger} from './config.mjs';
import {waitHttp} from './wait-storage.mjs';

const mode = process.argv[2];
const command = process.argv.slice(3);
if (!['app', 'migrate'].includes(mode) || command.length === 0) throw new Error('Usage: launcher.mjs app|migrate COMMAND [ARG...]');
const config = readJson(process.env.LAUNCHER_CONFIG || '/config/launcher.json');
const env = {...process.env, ...parseEnvironment(readFileSync(process.env.RUNTIME_ENV || '/stand-secrets/runtime.env', 'utf8'))};
const marker = process.env.MIGRATION_MARKER || '/stand-secrets/migrated';
const revision = process.env.MIGRATION_REVISION || config.migrationRevision || 'complete';
if (mode === 'app') {
  const paths = [...(config.waitFiles || []), ...(config.requireMigration === false ? [] : [marker])];
  const limit = positiveInteger(process.env.WAIT_ATTEMPTS, 1800);
  const pending = () => paths.some(path => !existsSync(path)) ||
    (config.requireMigration !== false && (!existsSync(marker) || readFileSync(marker, 'utf8') !== revision));
  for (let attempt = 0; pending(); attempt++) {
    if (attempt >= limit) throw new Error('Migration/output bindings not ready');
    await new Promise(resolve => setTimeout(resolve, 1000));
  }
  if (Object.keys(config.outputEnvironment || {}).length) {
    const bindings = readJson(process.env.OUTPUT_BINDINGS || '/outputs/output-bindings.json');
    for (const [name, binding] of Object.entries(config.outputEnvironment)) {
      if (!/^[A-Z][A-Z0-9_]*$/.test(name) || typeof bindings[binding] !== 'string') throw new Error('Invalid output environment');
      const url = new URL(bindings[binding]);
      if (!/^https?:$/.test(url.protocol)) throw new Error('Output binding must be HTTP(S)');
      env[name] = bindings[binding].replace(/\/$/, '');
    }
  }
  for (const [target, source] of Object.entries(config.environmentAliases || {})) {
    if (!/^[A-Z][A-Z0-9_]*$/.test(target) || !Object.hasOwn(env, source)) throw new Error('Invalid environment alias');
    env[target] = env[source];
  }
  for (const url of config.readyUrls || []) await waitHttp(url);
}
if (mode === 'migrate' && existsSync(marker)) unlinkSync(marker);
const child = spawn(command[0], command.slice(1), {env, stdio: 'inherit'});
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => child.kill(signal));
child.on('error', () => { console.error('Unable to start configured command'); process.exitCode = 1; });
child.on('exit', (code, signal) => {
  if (mode === 'migrate' && code === 0) writeFileSync(marker, revision, {mode: 0o444});
  process.exitCode = code ?? (signal ? 1 : 0);
});
