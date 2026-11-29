import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createServer, request} from 'node:http';
import {forwardRequest, isApiPath} from '../admin-proxy-routing.mjs';

test('UI sends only exact API root and descendants to the API', () => {
  for (const path of ['/api', '/api?x=1', '/api/', '/api/auth/login?next=/']) assert.equal(isApiPath(path), true);
  for (const path of ['/', '/assets/x.js', '/users', '/api-doc', '/apix', '/API']) assert.equal(isApiPath(path), false);
  assert.equal(isApiPath('/v1/auth', '/v1'), true);
  assert.equal(isApiPath('/v10', '/v1'), false);
});

test('proxy preserves methods, query, cookies and body while replacing spoofed forwarding headers', async () => {
  const api = createServer((req, res) => {
    let body = '';
    req.on('data', data => { body += data; });
    req.on('end', () => {
      res.setHeader('set-cookie', ['session=local; HttpOnly; Secure; Path=/api', 'csrf=local; Path=/']);
      res.setHeader('content-type', 'application/json');
      if (req.url === '/') return res.end('OK');
      res.end(JSON.stringify({method: req.method, path: req.url, cookie: req.headers.cookie,
        authorization: req.headers.authorization, proto: req.headers['x-forwarded-proto'],
        forwarded: req.headers['x-forwarded-for'], body}));
    });
  });
  const ui = createServer((req, res) => { res.setHeader('content-type', 'text/html'); res.end('<html>UI</html>'); });
  const listen = server => new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  await listen(api); await listen(ui);
  const gateway = createServer((req, res) => forwardRequest(req, res, '127.0.0.1',
    (isApiPath(req.url) ? api : ui).address().port));
  const legacy = createServer((req, res) => forwardRequest(req, res, '127.0.0.1', api.address().port));
  await listen(gateway); await listen(legacy);
  function read(server, path, method = 'GET', body = '') {
    return new Promise((resolve, reject) => {
      const req = request({hostname: '127.0.0.1', port: server.address().port, path, method,
        headers: {cookie: 'session=sent', authorization: 'Bearer local', 'x-forwarded-for': 'spoofed'}}, res => {
        let body = '';
        res.on('data', data => { body += data; });
        res.on('end', () => resolve({body, headers: res.headers}));
      });
      req.on('error', reject); req.end(body);
    });
  }
  try {
    for (const path of ['/api', '/api?x=1', '/api/auth/login?x=1']) {
      const result = await read(gateway, path, 'POST', 'payload');
      assert.deepEqual(JSON.parse(result.body), {method: 'POST', path, cookie: 'session=sent',
        authorization: 'Bearer local', proto: 'https', forwarded: '127.0.0.1', body: 'payload'});
      assert.equal(result.headers['set-cookie'].length, 2);
    }
    assert.equal((await read(gateway, '/')).body, '<html>UI</html>');
    assert.equal((await read(gateway, '/users/42')).body, '<html>UI</html>');
    assert.equal((await read(legacy, '/')).body, 'OK');
  } finally {
    await Promise.all([gateway, legacy, ui, api].map(server => new Promise(resolve => server.close(resolve))));
  }
});

test('upstream connection failures produce a bounded gateway error', async () => {
  const unavailable = createServer();
  await new Promise(resolve => unavailable.listen(0, '127.0.0.1', resolve));
  const port = unavailable.address().port;
  await new Promise(resolve => unavailable.close(resolve));
  const gateway = createServer((req, res) => forwardRequest(req, res, '127.0.0.1', port));
  await new Promise(resolve => gateway.listen(0, '127.0.0.1', resolve));
  try {
    const response = await fetch(`http://127.0.0.1:${gateway.address().port}/`, {signal: AbortSignal.timeout(5000)});
    assert.equal(response.status, 502);
    assert.equal(await response.text(), 'Upstream is not ready');
  } finally { await new Promise(resolve => gateway.close(resolve)); }
});
