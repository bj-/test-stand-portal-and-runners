import {readFileSync} from 'node:fs';
export const readJson = path => JSON.parse(readFileSync(path, 'utf8'));
export function parseEnvironment(text) {
  const result = {};
  for (const line of text.split(/\r?\n/).filter(Boolean)) {
    const split = line.indexOf('=');
    const name = line.slice(0, split), value = line.slice(split + 1);
    if (split < 1 || !/^[A-Z][A-Z0-9_]*$/.test(name) || !/^[A-Za-z0-9_@.:/,+-]+$/.test(value) || Object.hasOwn(result, name)) {
      throw new Error('Invalid generated environment');
    }
    result[name] = value;
  }
  return result;
}
export function positiveInteger(value, fallback) {
  const number = value === undefined ? fallback : Number(value);
  if (!Number.isSafeInteger(number) || number < 1 || number > 86400) throw new Error('Invalid timeout or port');
  return number;
}
