import {request as upstreamRequest} from 'node:http';

export function isApiPath(url, prefix = '/api') {
  const path = url.split('?', 1)[0];
  return path === prefix || path.startsWith(`${prefix}/`);
}
const hopByHop = ['connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailer', 'transfer-encoding', 'upgrade'];
function cleanHeaders(headers) {
  const result = {...headers};
  for (const key of [...hopByHop, ...(headers.connection || '').split(',').map(value => value.trim().toLowerCase())]) delete result[key];
  return result;
}
export function forwardRequest(request, response, hostname, port) {
  const headers = {...cleanHeaders(request.headers), 'x-forwarded-proto': 'https',
    'x-forwarded-host': request.headers.host || '',
    'x-forwarded-for': request.socket.remoteAddress || '127.0.0.1'};
  const upstream = upstreamRequest({hostname, port, method: request.method, path: request.url, headers}, result => {
    response.writeHead(result.statusCode || 502, cleanHeaders(result.headers));
    result.pipe(response);
    result.on('error', () => response.destroy());
    result.on('aborted', () => response.destroy());
  });
  upstream.setTimeout(30000, () => upstream.destroy());
  upstream.on('error', () => {
    if (response.headersSent) { response.destroy(); return; }
    response.writeHead(502, {'content-type': 'text/plain'});
    response.end('Upstream is not ready');
  });
  request.on('aborted', () => upstream.destroy());
  response.on('close', () => { if (!response.writableEnded) upstream.destroy(); });
  request.pipe(upstream);
}
