import {createServer} from 'node:https';
import {forwardRequest, isApiPath} from './admin-proxy-routing.mjs';
import {existsSync, readFileSync, writeFileSync, chmodSync} from 'node:fs';
import {isIP} from 'node:net';
import {spawnSync} from 'node:child_process';
import {readJson, positiveInteger} from './config.mjs';

const config = readJson(process.env.PROXY_CONFIG || '/config/proxy.json');
const bindingsFile = process.env.OUTPUT_BINDINGS || '/outputs/output-bindings.json';
for (let attempt = 0; !existsSync(bindingsFile); attempt++) {
  if (attempt >= positiveInteger(process.env.WAIT_ATTEMPTS, 1800)) throw new Error('Public output bindings not ready');
  await new Promise(resolve => setTimeout(resolve, 1000));
}
const bindings = readJson(bindingsFile);
const hosts = [...new Set([...(config.certificateHosts || ['localhost', '127.0.0.1', 'admin-gateway']),
  ...(config.publicBindings || ['adminUrl']).map(name => new URL(bindings[name]).hostname.replace(/^\[|\]$/g, ''))])].sort();
for (const host of hosts) if (!isIP(host) && !/^[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?$/.test(host)) throw new Error('Invalid TLS hostname');
const dir = process.env.SECRETS_DIR || '/stand-secrets';
const cert = `${dir}/admin-tls-cert.pem`, key = `${dir}/admin-tls-key.pem`, identity = `${dir}/admin-tls-host`;
const fingerprint = JSON.stringify(hosts);
if (!existsSync(cert) || !existsSync(key) || !existsSync(identity) || readFileSync(identity, 'utf8') !== fingerprint) {
  const san = hosts.map(host => `${isIP(host) ? 'IP' : 'DNS'}:${host}`).join(',');
  const result = spawnSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-sha256', '-noenc',
    '-keyout', key, '-out', cert, '-days', '365', '-subj', '/CN=Portable Admin', '-addext', `subjectAltName=${san}`], {stdio: 'ignore'});
  if (result.error || result.status !== 0) throw new Error('Unable to generate instance-local TLS certificate');
  chmodSync(key, 0o600);
  writeFileSync(identity, fingerprint, {mode: 0o644});
}
const tls = {key: readFileSync(key), cert: readFileSync(cert), minVersion: 'TLSv1.2'};
const api = config.api || {hostname: 'admin-api', port: 3000};
const ui = config.ui || {hostname: 'admin-web-ui', port: 8080};
const prefix = config.apiPrefix || '/api';
if (!/^\/[A-Za-z0-9/_-]*[A-Za-z0-9_-]$/.test(prefix)) throw new Error('Invalid API prefix');
createServer(tls, (request, response) => forwardRequest(request, response, api.hostname, api.port))
  .listen(positiveInteger(config.apiListenPort, 3443), '0.0.0.0');
if (process.env.ADMIN_WEB_UI_ENABLED === 'true') {
  createServer(tls, (request, response) => {
    const target = isApiPath(request.url, prefix) ? api : ui;
    forwardRequest(request, response, target.hostname, target.port);
  }).listen(positiveInteger(config.uiListenPort, 3444), '0.0.0.0');
}
console.log('Instance-local HTTPS gateways ready.');
