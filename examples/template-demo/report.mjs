import { spawnSync } from 'node:child_process';
import { copyFileSync, readFileSync } from 'node:fs';
// In the standalone runner /results/html can belong to JMeter. Its raw report
// must be retained independently of Allure. The legacy path stays unchanged.
const standalone = process.env.ALLURE_CONTAINER_PROFILE === 'runner';
const directory = standalone ? '/results/allure-html' : '/results/html';
const args = ['generate', '/results/allure-results', '--config', '/report/allurerc.json', '--output', directory];
if (standalone) args.push('--clean');
const result = spawnSync('allure', args, {stdio: 'inherit'});
if (result.error || result.status !== 0) process.exit(2);
copyFileSync(directory + '/index.html', '/results/allure-report.html');
const smoke = JSON.parse(readFileSync('/results/results.json', 'utf8'));
process.exit(smoke.failures === 0 ? 0 : 1);
