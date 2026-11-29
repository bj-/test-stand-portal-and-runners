import {randomUUID} from 'node:crypto';
import {mkdirSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
export default async function* reporter(source) {
  const directory = process.env.ALLURE_RESULTS_DIR;
  if (!directory) throw new Error('Set ALLURE_RESULTS_DIR');
  mkdirSync(directory, {recursive: true});
  for await (const event of source) {
    if (!['test:pass', 'test:fail'].includes(event.type) || event.data.details?.type === 'suite') continue;
    const uuid = randomUUID(), failed = event.type === 'test:fail';
    const stop = Date.now();
    const result = {uuid, name: `${failed ? '❔ не разобрано · ' : ''}${event.data.name}`,
      fullName: `api-stack-unit.${event.data.name}`, status: failed ? 'failed' : 'passed', stage: 'finished',
      start: stop - Math.ceil(event.data.details.duration_ms || 0), stop,
      labels: [{name: 'suite', value: 'API stack local unit'}, {name: 'severity', value: 'normal'}],
      ...(failed ? {statusDetails: {message: String(event.data.details.error)}} : {})};
    writeFileSync(join(directory, `${uuid}-result.json`), JSON.stringify(result, null, 2));
    yield `${result.status}: ${event.data.name}\n`;
  }
}
