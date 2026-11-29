import {randomBytes} from 'node:crypto';
import {existsSync, readFileSync, writeFileSync, chmodSync, chownSync, mkdirSync} from 'node:fs';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
import {readJson, parseEnvironment} from './config.mjs';

export function render(spec, previous) {
  const values = previous ? parseEnvironment(previous) : {};
  for (const [name, rule] of Object.entries(spec.values)) {
    if (!/^[A-Z][A-Z0-9_]*$/.test(name)) throw new Error('Invalid environment name');
    const expected = rule.literal;
    if (expected !== undefined && (typeof expected !== 'string' || !/^[A-Za-z0-9_@.:/,+-]+$/.test(expected))) throw new Error('Unsafe literal');
    const bytes = rule.randomHexBytes, prefix = rule.prefix || '';
    if (expected === undefined && (!Number.isInteger(bytes) || bytes < 8 || bytes > 64 || !/^[A-Za-z0-9_-]*$/.test(prefix))) throw new Error('Invalid random value rule');
    if (previous && !Object.hasOwn(values, name)) throw new Error(`Existing volume lacks ${name}; explicit migration required`);
    values[name] ??= expected ?? prefix + randomBytes(bytes).toString('hex');
    const matchesRandom = value => value.startsWith(prefix) && new RegExp(`^[a-f0-9]{${bytes * 2}}$`).test(value.slice(prefix.length));
    if (expected !== undefined ? values[name] !== expected : !matchesRandom(values[name])) throw new Error(`Existing ${name} differs`);
  }
  return Object.entries(values).map(([name, value]) => `${name}=${value}\n`).join('');
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const dir = process.env.SECRETS_DIR || '/stand-secrets';
  const spec = readJson(process.env.SECRET_SPEC || '/config/secret-spec.json');
  mkdirSync(dir, {recursive: true});
  const file = join(dir, 'runtime.env');
  const previous = existsSync(file) ? readFileSync(file, 'utf8') : undefined;
  const content = render(spec, previous);
  if (!previous) writeFileSync(file, content, {mode: 0o444, flag: 'wx'});
  for (const [filename, mapping] of Object.entries(spec.files || {})) {
    if (!/^[a-z0-9-]+\.env$/.test(filename) || filename === 'runtime.env') throw new Error('Invalid derived filename');
    const values = parseEnvironment(content), output = {};
    for (const [target, source] of Object.entries(mapping)) {
      if (typeof source === 'object' && typeof source?.literal === 'string') output[target] = source.literal;
      else {
        if (!Object.hasOwn(values, source)) throw new Error('Missing derived value');
        output[target] = values[source];
      }
    }
    const derived = Object.entries(output).map(([key, value]) => `${key}=${value}\n`).join('');
    parseEnvironment(derived);
    const path = join(dir, filename);
    if (!existsSync(path)) writeFileSync(path, derived, {mode: 0o444, flag: 'wx'});
    else if (readFileSync(path, 'utf8') !== derived) throw new Error('Existing derived configuration differs');
  }
  // Readable only inside the project network/volumes; runtime UID may publish the migration marker.
  if (process.platform !== 'win32') {
    chownSync(dir, spec.runtimeUid ?? 1000, spec.runtimeGid ?? 1000);
    chmodSync(dir, 0o755);
    for (const owner of spec.volumeOwners || []) chownSync(owner.path, owner.uid, owner.gid);
  }
  console.log('Generated configuration is ready (values omitted).');
}
