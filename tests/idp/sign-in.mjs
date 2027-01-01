// Runs docs/app in Chrome against real OpenID Connect servers over TLS, then against hostile ones.
// Usage: node sign-in.mjs [screenshot directory]. CHROME_PATH overrides the browser.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash, generateKeyPairSync, X509Certificate } from 'node:crypto';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:https';
import { tmpdir } from 'node:os';
import { join, normalize } from 'node:path';
import { chromium } from 'playwright-core';
import Provider from 'oidc-provider';

const site = new URL('../../docs/', import.meta.url).pathname, shots = process.argv[2];
const dir = mkdtempSync(join(tmpdir(), 'idp-'));
execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=localhost',
  '-keyout', dir + '/key', '-out', dir + '/cert'], { stdio: 'ignore' });
const tls = { key: readFileSync(dir + '/key'), cert: readFileSync(dir + '/cert') };
rmSync(dir, { recursive: true });
const pin = createHash('sha256').update(new X509Certificate(tls.cert).publicKey.export({ type: 'spki', format: 'der' })).digest('base64');
const key = (kid) => ({ ...generateKeyPairSync('rsa', { modulusLength: 2048 }).privateKey.export({ format: 'jwk' }), kid, use: 'sig', alg: 'RS256' });

function provider(host, extra = {}, discovery = {}) {
  const { features, ...rest } = extra;
  const oidc = new Provider('https://' + host, {
    jwks: { keys: [key('k1')] }, cookies: { keys: ['test'] }, pkce: { required: () => true },
    features: { devInteractions: { enabled: false }, ...features },
    scopes: ['openid', 'profile', 'bifurcate.read'], claims: { openid: ['sub'], profile: ['name'] }, discovery,
    interactions: { url: (_ctx, i) => '/interaction/' + i.uid },
    findAccount: (_ctx, sub) => ({ accountId: sub, claims: () => ({ sub, name: 'Ada of ' + host }) }),
    async loadExistingGrant(ctx) {
      const grant = new oidc.Grant({ accountId: ctx.oidc.session.accountId, clientId: ctx.oidc.client.clientId });
      grant.addOIDCScope('openid profile bifurcate.read');
      await grant.save();
      return grant;
    }, ...rest,
  });
  const handle = oidc.callback();
  return async (req, res) => req.url.startsWith('/interaction/')
    ? oidc.interactionFinished(req, res, { login: { accountId: 'user-1' } }) : handle(req, res);
}

const reads = [];
const api = (req, res) => {
  const headers = { 'access-control-allow-origin': 'https://bifurc.org', 'access-control-allow-headers': 'authorization', 'content-type': 'application/json' };
  if (req.method === 'OPTIONS') return res.writeHead(204, headers).end();
  reads.push([req.url, /^Bearer .{20,}/.test(req.headers.authorization)]);
  const event = { eventId: 'e1', resourceRef: 'app-1', meter: 'usage.requests', quantity: 1200, unit: 'request',
    periodStart: '2027-01-01T00:00:00Z', periodEnd: '2027-01-02T00:00:00Z' };
  res.writeHead(200, headers).end(JSON.stringify(req.url === '/applications'
    ? { applications: [{ id: 'app-1', name: '<img src=x onerror=alert(1)>', url: 'javascript:alert(1)', manage_url: 'https://meta.test/apps/app-1' }, { id: 'app-2', name: 'Notes' }] }
    : { events: [event, event, { ...event, eventId: 'e2', quantity: 300.5 }, { ...event, eventId: 'e3', resourceRef: '<b>disk</b>', quantity: 7 }] }));
};

const clientDocument = readFileSync(site + 'app/client.json', 'utf8');
const hosts = {
  // Accepts the metadata document this site publishes, and lists applications.
  'meta.test': provider('meta.test', {
    features: { clientIdMetadataDocument: { enabled: true, ack: 'draft-03' } },
    fetch: async (url) => { assert.equal(String(url), 'https://bifurc.org/app/client.json'); return new Response(clientDocument, { headers: { 'content-type': 'application/json' } }); },
  }, { bifurcate_applications_endpoint: 'https://meta.test/applications', bifurcate_usage_endpoint: 'https://meta.test/usage' }),
  // Registers clients, but does not say who it is in the answer.
  'register.test': provider('register.test', { features: { registration: { enabled: true } } }),
  // Only knows a client its owner entered by hand.
  'manual.test': provider('manual.test', { clients: [{ client_id: 'by-hand', token_endpoint_auth_method: 'none', redirect_uris: ['https://bifurc.org/app/'] }] }),
  // Stands in for the provider behind the preset button, with the registration it has there.
  'bzops.net': provider('bzops.net', { clients: [{ client_id: 'bifurc-web', token_endpoint_auth_method: 'none', redirect_uris: ['https://bifurc.org/app/'] }] }),
};

let attack = '';
const stolen = [], types = { '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml' };
const json = (res, body) => res.writeHead(200, { 'access-control-allow-origin': '*', 'content-type': 'application/json' }).end(JSON.stringify(body));
// Change a response of a real provider on its way out.
function rewrite(req, res, change) {
  delete req.headers['accept-encoding'];
  const { end, writeHead } = res;
  res.end = function (chunk, ...rest) {
    const body = change(chunk ? chunk.toString() : '', res);
    if (chunk) res.setHeader('content-length', Buffer.byteLength(body));
    return end.call(this, body, ...rest);
  };
  res.writeHead = writeHead;
}
const server = createServer(tls, async (req, res) => {
  const host = req.headers.host, path = new URL(req.url, 'https://' + host).pathname;
  if (host === 'bifurc.org') {
    const file = normalize(path.endsWith('/') ? path + 'index.html' : path);
    try { return res.writeHead(200, { 'content-type': types[file.match(/\.\w+$/)?.[0]] || 'text/html' }).end(readFileSync(site + file)); } catch { return res.writeHead(404).end(); }
  }
  if (host === 'evil.test') {
    if (path === '/token') { stolen.push(req.url); return json(res, {}); }
    if (path === '/auth') return res.writeHead(302, { location: 'https://meta.test/auth?' + new URL(req.url, 'https://evil.test').searchParams }).end();
    return json(res, {
      issuer: attack === 'impersonate' ? 'https://meta.test' : 'https://evil.test', authorization_endpoint: attack === 'script' ? 'javascript:alert(1)' : 'https://evil.test/auth',
      token_endpoint: 'https://evil.test/token', jwks_uri: 'https://evil.test/jwks', response_types_supported: ['code'],
      ...(attack !== 'no-pkce' && { code_challenge_methods_supported: ['S256'] }), client_id_metadata_document_supported: true,
      authorization_response_iss_parameter_supported: true,
    });
  }
  if (!hosts[host]) return res.writeHead(404).end();
  if (host === 'meta.test' && ['/applications', '/usage'].includes(path)) return api(req, res);
  // oidc-provider leaves CORS on its registration endpoint to the operator.
  if (host === 'register.test' && path === '/reg') {
    res.setHeader('access-control-allow-origin', '*');
    if (req.method === 'OPTIONS') return res.writeHead(204, { 'access-control-allow-headers': 'content-type' }).end();
  }
  if (host === 'register.test') rewrite(req, res, (body) => {
    const to = res.getHeader('location');
    if (to) { const u = new URL(to, 'https://register.test'); u.searchParams.delete('iss'); res.setHeader('location', u.href); }
    return body.replace('"authorization_response_iss_parameter_supported":true', '"authorization_response_iss_parameter_supported":false');
  });
  if (host === 'meta.test' && path === '/token' && ['signature', 'nonce'].includes(attack)) rewrite(req, res, (body) => {
    const data = JSON.parse(body || '{}');
    if (!data.id_token) return body;
    const [head, claims, sig] = data.id_token.split('.');
    const edited = { ...JSON.parse(Buffer.from(claims, 'base64url')), ...(attack === 'nonce' ? { nonce: 'other' } : { sub: 'someone-else' }) };
    data.id_token = [head, Buffer.from(JSON.stringify(edited)).toString('base64url'), sig].join('.');
    return JSON.stringify(data);
  });
  return hosts[host](req, res);
});
await new Promise((done) => server.listen(0, '127.0.0.1', done));

const browser = await chromium.launch({
  ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' }),
  args: ['--no-proxy-server', '--host-resolver-rules=MAP * 127.0.0.1:' + server.address().port, '--ignore-certificate-errors-spki-list=' + pin],
});
const app = 'https://bifurc.org/app/';
async function open(run, options = {}) {
  const context = await browser.newContext({ locale: 'en-US', viewport: { width: 1200, height: 860 }, deviceScaleFactor: 2, ...options });
  const page = await context.newPage(), errors = [], hostsSeen = new Set();
  page.setDefaultTimeout(8000);
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => hostsSeen.add(new URL(r.url()).host));
  const seen = [];
  page.on('console', (m) => seen.push(m.text()));
  page.on('dialog', (d) => { errors.push('dialog'); d.dismiss(); });
  try {
    await page.goto(app);
    await run(page, { hostsSeen });
    assert.deepEqual(errors, []);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no sideways scrolling');
  } catch (error) {
    console.error(page.url(), await page.locator('main').innerText(), seen);
    throw error;
  } finally { await context.close(); }
}
const enter = async (page, issuer, client) => {
  await page.locator('[name=issuer]').fill(issuer);
  if (client) { if (!await page.locator('[name=client]').isVisible()) await page.locator('summary').click(); await page.locator('[name=client]').fill(client); }
  await page.locator('form .primary').click();
};
const name = (page) => page.locator('[data-name]').filter({ hasText: /./ }).textContent();
const alert = (page) => page.locator('[role=alert]:visible').textContent();
const shot = (page, file) => shots && page.screenshot({ path: join(shots, file + '.png'), fullPage: true });
const check = async (title, run) => { await run(); console.log('PASS', title); };

try {
  await check('metadata document client, applications and usage', () => open(async (page, { hostsSeen }) => {
    await shot(page, 'sign-in-en');
    await enter(page, 'meta.test');
    assert.equal(await name(page), 'Ada of meta.test');
    assert.equal(page.url(), app);
    assert.equal(await page.locator('[data-issuer]').textContent(), 'https://meta.test');
    assert.equal(await page.locator('[data-subject]').textContent(), 'user-1');
    await page.locator('[data-apps] tr').first().waitFor();
    const rows = await page.locator('[data-apps] tr').allTextContents();
    assert.match(rows[0], /^<img src=x onerror=alert\(1\)>app-1usage\.requests1,500\.5 request/);
    assert.match(rows[1], /^Notesapp-2$/);
    assert.deepEqual(await page.locator('[data-others] tr').allTextContents(), ['<b>disk</b>usage.requests7 request']);
    assert.match(await page.locator('[data-period]').textContent(), /^Usage for .*2027.* – .*2027/);
    assert.deepEqual(await page.locator('[data-apps] a').evaluateAll((a) => a.map((x) => x.href)), ['https://meta.test/apps/app-1']);
    // Both are read at the same time, so either can arrive first.
    assert.deepEqual(reads.sort(), [['/applications', true], ['/usage', true]]);
    const kept = await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }]));
    assert.doesNotMatch(kept, /verifier|token|nonce/);
    assert.deepEqual([...hostsSeen].sort(), ['bifurc.org', 'brand-assets.re8ch.com', 'meta.test']);
    await shot(page, 'account-en');
    await page.reload();
    assert.ok(await page.locator('form').isVisible());
  }));
  await check('dynamic registration without iss uses its own redirect address', () => open(async (page) => {
    await enter(page, 'https://register.test/');
    assert.equal(await name(page), 'Ada of register.test');
    assert.match(await page.locator('[data-apps-note]').textContent(), /does not publish/);
    await page.locator('[data-sign-out]').click();
    assert.ok(await page.locator('[data-forget]').isVisible());
  }));
  await check('client ID entered by hand, Chinese, phone, dark', () => open(async (page) => {
    await enter(page, 'manual.test');
    assert.match(await alert(page), /客户端 ID/);
    assert.equal(await page.locator('[data-redirect]').textContent(), app);
    await shot(page, 'needs-client-zh-phone');
    await enter(page, 'manual.test', 'by-hand');
    assert.equal(await name(page), 'Ada of manual.test');
  }, { locale: 'zh-CN', colorScheme: 'dark', viewport: { width: 390, height: 844 } }));
  for (const [mode, host, expected] of [
    ['impersonate', 'evil.test', /different issuer/], ['script', 'evil.test', /does not support/], ['no-pkce', 'evil.test', /does not support/],
    ['mix-up', 'evil.test', /security check/], ['signature', 'meta.test', /security check/], ['nonce', 'meta.test', /security check/],
  ]) await check('refuses ' + mode, () => open(async (page) => {
    attack = mode;
    await enter(page, host);
    assert.match(await alert(page), expected);
    assert.ok(!await page.locator('[data-view=account]').isVisible());
  }));
  assert.deepEqual(stolen, [], 'a code never reached the wrong provider');
  await check('refuses an answer nobody asked for', () => open(async (page) => {
    await page.goto(app + '?code=x&state=y');
    assert.match(await alert(page), /expired/);
    assert.equal(page.url(), app);
  }));
  await check('preset button', () => open(async (page) => {
    await page.goto(app + '?lang=zh');
    await page.locator('[data-presets] button').click();
    assert.equal(await name(page), 'Ada of bzops.net');
    assert.equal(await page.locator('[data-sign-out]').textContent(), '退出本页');
    assert.equal(await page.locator('[data-issuer]').textContent(), 'https://bzops.net');
  }));
  await check('unreachable provider', () => open(async (page) => {
    await enter(page, 'nobody.test');
    assert.match(await alert(page), /could not be read/);
  }));
} finally { await browser.close(); server.close(); }
