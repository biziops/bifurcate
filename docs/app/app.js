// Sign-in with any identity provider that follows docs/protocol/v0.md.
// There is no backend: the browser talks to the provider directly. Tokens stay in memory, so a
// reload signs this page out. Only the chosen issuer and public client IDs are stored.
import * as oauth from './vendor/oauth4webapi-3.8.9.js';
import { texts } from './texts.js?v=f2b84024ef';

// Shown as buttons above the form. Every entry goes through the same checks as a typed issuer.
const PRESETS = [{ name: 'BiziOps', issuer: 'https://bzops.net', client: 'bifurc-web' }];
const PENDING = 'bifurcate.signin.pending', LAST = 'bifurcate.signin.last', LANG = 'bifurcate.lang';
const clientKey = issuer => 'bifurcate.signin.client:' + issuer.trim().replace(/\/$/, '');
const base = new URL('./', location.href);
base.search = base.hash = '';
const $ = selector => document.querySelector(selector);
const stored = key => { try { return localStorage.getItem(key); } catch { return null; } };
const store = (key, value) => { try { value === null ? localStorage.removeItem(key) : localStorage.setItem(key, value); } catch { /* blocked */ } };

const theme = stored('re8ch-product-theme');
document.documentElement.dataset.theme =
  theme === 'dark' || (theme !== 'light' && matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light';

class Refused extends Error { constructor(key) { super(key); this.key = key; } }
const loopback = url => ['localhost', '127.0.0.1'].includes(url.hostname);
const secure = url => url.protocol === 'https:' || (url.protocol === 'http:' && loopback(url));
const options = issuer => ({
  signal: () => AbortSignal.timeout(15000),
  // Plain HTTP is for a provider on this computer only.
  [oauth.allowInsecureRequests]: loopback(new URL(issuer)),
});

function parseIssuer(text) {
  const raw = text.trim();
  let url;
  try { url = new URL(/^[a-z]+:\/\//i.test(raw) ? raw : 'https://' + raw); } catch { throw new Refused('badIssuer'); }
  if (!secure(url) || url.username || url.password || url.search || url.hash) throw new Refused('badIssuer');
  return url;
}

async function discover(url) {
  const at = url.href.replace(/\/$/, '');
  let response, named;
  try {
    response = await fetch(at + '/.well-known/openid-configuration',
      { credentials: 'omit', redirect: 'error', cache: 'no-cache', signal: AbortSignal.timeout(15000) });
    named = (await response.clone().json()).issuer;
  } catch { throw new Refused('unreachable'); }
  // The document must name the address it was read from. Only a final slash may differ.
  if (typeof named !== 'string' || named.replace(/\/$/, '') !== at) throw new Refused('wrongIssuer');
  let as;
  try { as = await oauth.processDiscoveryResponse(new URL(named), response); } catch { throw new Refused('unreachable'); }
  const endpoint = value => { try { const u = new URL(value); return u.protocol === 'https:' || (loopback(url) && secure(u)); } catch { return false; } };
  if (![as.authorization_endpoint, as.token_endpoint, as.jwks_uri].every(endpoint) ||
      !as.code_challenge_methods_supported?.includes('S256') ||
      (as.response_types_supported && !as.response_types_supported.includes('code'))) throw new Refused('unsupported');
  return as;
}

// RFC 9207 `iss` tells this page which provider answered. Without it the provider gets a
// redirect address of its own, so an answer meant for another provider cannot be mixed up.
async function redirectFor(as) {
  const url = new URL(base);
  if (!as.authorization_response_iss_parameter_supported) url.searchParams.set('idp', await issuerTag(as.issuer));
  return url.href;
}
async function issuerTag(issuer) {
  return (await oauth.calculatePKCECodeChallenge(issuer)).slice(0, 16);
}

function scopes(as) {
  const known = as.scopes_supported;
  return ['openid', ...(!known || known.includes('profile') ? ['profile'] : []),
    ...(known?.includes('bifurcate.read') ? ['bifurcate.read'] : [])].join(' ');
}

async function clientFor(as, typed, redirect) {
  if (typed) { store(clientKey(as.issuer), typed); return typed; }
  const known = stored(clientKey(as.issuer));
  if (known) return known;
  if (as.client_id_metadata_document_supported && as.authorization_response_iss_parameter_supported &&
      base.protocol === 'https:') return new URL('client.json', base).href;
  if (!as.registration_endpoint) throw new Refused('needsClient');
  let id;
  try {
    const response = await oauth.dynamicClientRegistrationRequest(as, {
      client_name: 'Bifurcate', client_uri: new URL('/', base).href, redirect_uris: [redirect],
      grant_types: ['authorization_code'], response_types: ['code'], token_endpoint_auth_method: 'none', scope: scopes(as),
    }, options(as.issuer));
    id = (await oauth.processDynamicClientRegistrationResponse(response)).client_id;
  } catch { throw new Refused('needsClient'); }
  store(clientKey(as.issuer), id);
  return id;
}

async function signIn(issuer, typed) {
  const as = await discover(parseIssuer(issuer));
  const redirect = await redirectFor(as);
  // Show the exact address to register, in case the provider needs a client ID.
  $('[data-redirect]').textContent = redirect;
  const client = await clientFor(as, typed, redirect);
  const pending = {
    issuer: as.issuer, client, redirect, verifier: oauth.generateRandomCodeVerifier(),
    state: oauth.generateRandomState(), nonce: oauth.generateRandomNonce(),
  };
  const url = new URL(as.authorization_endpoint);
  for (const [key, value] of Object.entries({
    client_id: client, redirect_uri: redirect, response_type: 'code', scope: scopes(as), state: pending.state,
    nonce: pending.nonce, code_challenge: await oauth.calculatePKCECodeChallenge(pending.verifier), code_challenge_method: 'S256',
  })) url.searchParams.set(key, value);
  sessionStorage.setItem(PENDING, JSON.stringify(pending));
  store(LAST, as.issuer);
  location.assign(url);
}

async function finish(params) {
  let pending;
  try { pending = JSON.parse(sessionStorage.getItem(PENDING)); } catch { /* treated as missing */ }
  sessionStorage.removeItem(PENDING);
  if (!pending || pending.state !== params.get('state')) throw new Refused('stale');
  if (new URL(pending.redirect).searchParams.get('idp') !== params.get('idp')) throw new Refused('rejected');
  const as = await discover(new URL(pending.issuer));
  const client = { client_id: pending.client };
  const opts = options(as.issuer);
  let tokens, claims;
  try {
    const answer = oauth.validateAuthResponse(as, client, params, pending.state);
    const response = await oauth.authorizationCodeGrantRequest(as, client, oauth.None(), answer, pending.redirect, pending.verifier, opts);
    tokens = await oauth.processAuthorizationCodeResponse(as, client, response, { expectedNonce: pending.nonce, requireIdToken: true });
    await oauth.validateApplicationLevelSignature(as, response, opts);
    claims = oauth.getValidatedIdTokenClaims(tokens);
  } catch (error) {
    console.warn('Sign-in refused:', error.code || error.name);
    if (error instanceof oauth.AuthorizationResponseError && error.error === 'access_denied') throw new Refused('denied');
    if (error instanceof oauth.ResponseBodyError && error.error === 'invalid_client') store(clientKey(as.issuer), null);
    throw new Refused(error instanceof TypeError ? 'tokenUnreachable' : 'rejected');
  }
  let name = claims.name || claims.preferred_username;
  if (!name && as.userinfo_endpoint) {
    try {
      const info = await oauth.processUserInfoResponse(as, client, claims.sub,
        await oauth.userInfoRequest(as, client, tokens.access_token, opts));
      name = info.name || info.preferred_username;
    } catch { /* The name is for display only. */ }
  }
  return { as, token: tokens.access_token, subject: claims.sub, name: typeof name === 'string' ? name : '' };
}

async function read(account, endpoint) {
  const url = new URL(endpoint);
  if (url.protocol !== 'https:' && !(loopback(new URL(account.as.issuer)) && secure(url))) throw Error('insecure endpoint');
  const response = await fetch(url, {
    headers: { Accept: 'application/json', Authorization: 'Bearer ' + account.token },
    credentials: 'omit', redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) throw Error('status ' + response.status);
  return response.json();
}

async function loadApplications(account) {
  const list = account.as.bifurcate_applications_endpoint, usage = account.as.bifurcate_usage_endpoint;
  if (!list) return { note: 'noApps' };
  const totals = new Map();
  const [apps, events] = await Promise.allSettled([read(account, list), usage ? read(account, usage) : { events: [] }]);
  if (apps.status === 'rejected' || !Array.isArray(apps.value?.applications)) return { note: 'appsFailed' };
  const usageOk = events.status === 'fulfilled' && Array.isArray(events.value?.events);
  const seen = new Set(), period = [Infinity, -Infinity];
  for (const event of usageOk ? events.value.events : []) {
    if (!event || !Number.isFinite(event.quantity) || seen.has(event.eventId)) continue;
    seen.add(event.eventId);
    const from = Date.parse(event.periodStart), to = Date.parse(event.periodEnd);
    if (from < to) { period[0] = Math.min(period[0], from); period[1] = Math.max(period[1], to); }
    const meters = totals.get(event.resourceRef) || new Map(), key = JSON.stringify([event.meter, event.unit]);
    meters.set(key, (meters.get(key) || 0) + event.quantity);
    totals.set(event.resourceRef, meters);
  }
  const rows = apps.value.applications.filter(app => typeof app?.id === 'string' && app.id);
  // Usage of anything that is not in the list is shown too, under its own reference.
  const listed = new Set(rows.map(app => app.id));
  const others = [...totals.keys()].filter(ref => typeof ref === 'string' && !listed.has(ref)).sort();
  return { rows, totals, others, period: period[0] < period[1] ? period : null,
    note: !usageOk ? 'usageFailed' : rows.length ? '' : 'emptyApps' };
}

// --- page ---
const chosen = new URLSearchParams(location.search).get('lang');
// Remembered, so that the page is in the same language after the trip to the provider.
if (chosen) store(LANG, chosen);
let lang = chosen || stored(LANG) || navigator.language;
let account = null, apps = null, error = '', busy = '';
const t = key => texts[lang][key];

function link(text, href) {
  try { if (new URL(href).protocol !== 'https:') return null; } catch { return null; }
  const a = document.createElement('a');
  Object.assign(a, { textContent: text, href, rel: 'noopener noreferrer', target: '_blank' });
  return a;
}

function render() {
  lang = lang.toLowerCase().startsWith('zh') ? 'zh' : 'en';
  document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en';
  document.title = t('pageTitle') + ' | Bifurcate';
  document.querySelectorAll('[data-t]').forEach(el => { el.textContent = t(el.dataset.t); });
  document.querySelectorAll('[data-page]').forEach(el => { el.setAttribute('href', (lang === 'zh' ? '/zh' : '') + el.dataset.page); });
  $('[data-lang]').textContent = lang === 'zh' ? 'English' : '简体中文';
  $('[role=alert]').hidden = !error;
  $('[role=alert]').textContent = error && t(error);
  $('[data-busy]').hidden = !busy;
  $('[data-busy]').textContent = busy && t(busy);
  $('[data-view=sign-in]').hidden = !!account || busy === 'finishing';
  $('[data-view=account]').hidden = !account;
  document.querySelectorAll('form button, [data-presets] button').forEach(el => { el.disabled = !!busy; });
  $('[data-presets]').replaceChildren(...PRESETS.map(preset => {
    const button = document.createElement('button');
    Object.assign(button, { type: 'button', className: 'primary', textContent: t('continueWith') + preset.name, disabled: !!busy });
    button.onclick = () => attempt(preset.issuer, preset.client);
    return button;
  }));
  if (!account) return;
  $('[data-name]').textContent = account.name || t('account');
  $('[data-issuer]').textContent = account.as.issuer;
  $('[data-subject]').textContent = account.subject;
  const note = apps ? apps.note : 'loadingApps';
  $('[data-apps-note]').hidden = !note;
  $('[data-apps-note]').textContent = note && t(note);
  const locale = document.documentElement.lang;
  const cell = (...content) => { const td = document.createElement('td'); td.append(...content); return td; };
  const element = (tag, text) => Object.assign(document.createElement(tag), { textContent: text });
  const item = (name, ref, links) => {
    const tr = document.createElement('tr');
    const usage = [...apps.totals.get(ref) || []].map(([key, quantity]) => {
      const [meter, unit] = JSON.parse(key), row = document.createElement('div');
      row.append(element('code', meter), element('span', quantity.toLocaleString(locale, { maximumFractionDigits: 6 }) + ' ' + unit));
      return row;
    });
    tr.append(cell(element('b', name), ...(name === ref ? [] : [element('code', ref)])), cell(...usage));
    if (links) tr.append(cell(...links.filter(Boolean)));
    return tr;
  };
  const rows = apps?.rows || [], others = apps?.others || [];
  $('[data-apps]').replaceChildren(...rows.map(app =>
    item(typeof app.name === 'string' && app.name ? app.name : app.id, app.id,
      [link(t('open'), app.url), link(t('manage'), app.manage_url)])));
  $('[data-apps]').closest('.card').hidden = !rows.length;
  $('[data-others-title]').hidden = $('[data-others]').closest('.card').hidden = !others.length;
  $('[data-others]').replaceChildren(...others.map(ref => item(ref, ref)));
  const time = value => new Date(value).toLocaleString(locale, { dateStyle: 'medium', timeStyle: 'short' });
  $('[data-period]').hidden = !apps?.period;
  $('[data-period]').textContent = apps?.period ? t('period') + apps.period.map(time).join(' – ') : '';
}

const form = $('form');
function showForget() {
  $('[data-forget]').hidden = !stored(clientKey(form.elements.issuer.value));
}

async function attempt(issuer, client) {
  error = ''; busy = 'connecting'; render();
  try { await signIn(issuer, client); return; } catch (reason) {
    if (!(reason instanceof Refused)) console.error(reason);
    error = reason.key || 'failed';
  }
  busy = ''; render();
  if (error === 'needsClient') { $('details').open = true; form.elements.client.focus(); }
}

form.onsubmit = event => { event.preventDefault(); if (!busy) attempt(form.elements.issuer.value, form.elements.client.value.trim()); };
form.elements.issuer.oninput = showForget;
$('[data-forget]').onclick = () => { store(clientKey(form.elements.issuer.value), null); showForget(); };
$('[data-lang]').onclick = () => { lang = lang === 'zh' ? 'en' : 'zh'; store(LANG, lang); render(); };
$('[data-sign-out]').onclick = () => { account = apps = null; render(); form.elements.issuer.focus(); };
// Coming back with the browser's Back button must not leave the form disabled.
window.addEventListener('pageshow', event => { if (event.persisted) { busy = ''; render(); } });

form.elements.issuer.value = stored(LAST) || '';
$('[data-redirect]').textContent = base.href;
showForget();

// A framed sign-in form could be covered by another site's page.
if (window.top === window.self) {
  const params = new URLSearchParams(location.search);
  // Keep the code out of history before anything else happens.
  if (location.search) history.replaceState(null, '', base);
  if (params.has('state') && (params.has('code') || params.has('error'))) {
    busy = 'finishing'; render();
    try { account = await finish(params); } catch (reason) {
      if (!(reason instanceof Refused)) console.error(reason);
      error = reason.key || 'failed';
    }
    busy = '';
  }
  render();
  if (account) { const current = account; const result = await loadApplications(current); if (account === current) { apps = result; render(); } }
}
