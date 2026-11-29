import {positiveInteger} from './config.mjs';
export async function waitHttp(url, {attempts = 120, timeoutMs = 2000, intervalMs = 1000} = {}) {
  if (!/^https?:$/.test(new URL(url).protocol)) throw new Error('Invalid readiness URL');
  for (let attempt = 0; attempt < attempts; attempt++) {
    try {
      const response = await fetch(url, {signal: AbortSignal.timeout(timeoutMs)});
      await response.body?.cancel();
      if (response.ok) return;
    } catch {}
    if (attempt + 1 < attempts) await new Promise(resolve => setTimeout(resolve, intervalMs));
  }
  throw new Error('Dependency readiness timed out');
}
if (process.argv[1]?.endsWith('wait-storage.mjs')) {
  await waitHttp(process.env.STORAGE_READY_URL || 'http://minio:9000/minio/health/ready', {
    attempts: positiveInteger(process.env.WAIT_ATTEMPTS, 120),
  });
}
