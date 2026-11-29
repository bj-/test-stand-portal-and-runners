import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdirSync, mkdtempSync, writeFileSync, readFileSync, existsSync} from 'node:fs';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawnSync} from 'node:child_process';

test('migration marker tracks successful revision, disappears after failure and blocks stale app startup', () => {
  const root = fileURLToPath(new URL('../.validation/', import.meta.url));
  mkdirSync(root, {recursive: true});
  const dir = mkdtempSync(join(root, 'launcher-fixture-'));
  const environment = join(dir, 'runtime-fixture.txt'), config = join(dir, 'launcher.json'), marker = join(dir, 'migration.marker');
  writeFileSync(environment, 'TEST_VALUE=application\n');
  writeFileSync(config, JSON.stringify({migrationRevision: 'old', readyUrls: []}));
  const env = {...process.env, RUNTIME_ENV: environment, LAUNCHER_CONFIG: config, MIGRATION_MARKER: marker,
    MIGRATION_REVISION: 'selected-sha', WAIT_ATTEMPTS: '1'};
  const launch = (mode, script) => spawnSync(process.execPath, [fileURLToPath(new URL('../launcher.mjs', import.meta.url)),
    mode, process.execPath, '-e', script], {env, encoding: 'utf8', timeout: 10000});
  const migrated = launch('migrate', 'process.exit(0)');
  assert.equal(migrated.status, 0, migrated.stderr);
  assert.equal(readFileSync(marker, 'utf8'), 'selected-sha');
  const started = launch('app', "if(process.env.TEST_VALUE!=='application')process.exit(2)");
  assert.equal(started.status, 0, started.stderr);
  const failed = launch('migrate', 'process.exit(7)');
  assert.equal(failed.status, 7);
  assert.equal(existsSync(marker), false);
  writeFileSync(marker, 'stale-sha');
  const stale = launch('app', 'process.exit(0)');
  assert.equal(stale.status, 1);
  assert.match(stale.stderr, /Migration\/output bindings not ready/);
});
