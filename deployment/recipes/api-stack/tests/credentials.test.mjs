import {test} from 'node:test';
import assert from 'node:assert/strict';
import {render} from '../credentials.mjs';
import {parseEnvironment} from '../config.mjs';
const spec = {values: {DB_NAME: {literal: 'application'}, SECRET: {randomHexBytes: 32}}};
test('credentials persist generated values and reject an incompatible existing volume', () => {
  const first = render(spec);
  assert.match(parseEnvironment(first).SECRET, /^[a-f0-9]{64}$/);
  assert.equal(render(spec, first), first);
  assert.throws(() => render(spec, 'DB_NAME=other\nSECRET=' + 'a'.repeat(64)));
  assert.throws(() => render(spec, 'DB_NAME=application\n'));
  assert.throws(() => render(spec, 'DB_NAME=application\nSECRET=short\n'));
  const legacyIdentity = {values: {STORAGE_USER: {randomHexBytes: 8, prefix: 'stand'}}};
  const identity = 'STORAGE_USER=stand0123456789abcdef\n';
  assert.equal(render(legacyIdentity, identity), identity);
});
test('shell-sourceable configuration rejects substitution, newlines and duplicate variables', () => {
  for (const literal of ['$(id)', '`id`', 'a\nOTHER=value', "'quoted'", 'two words', 'value;id']) {
    assert.throws(() => render({values: {NAME: {literal}}}));
  }
  assert.throws(() => parseEnvironment('NAME=one\nNAME=two\n'));
  assert.throws(() => render({values: {NAME: {randomHexBytes: 2}}}));
});
