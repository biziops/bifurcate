// Browsers keep these files for hours, so each address carries a hash of its content.
// `node versions.mjs` reports a stale address, `node versions.mjs --write` updates it.
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
const app = new URL('../../docs/app/', import.meta.url), stale = [];
// texts.js comes first: its address is part of app.js.
for (const [file, user] of [['texts.js', 'app.js'], ['app.js', 'index.html'], ['app.css', 'index.html']]) {
  const version = createHash('sha256').update(readFileSync(new URL(file, app))).digest('hex').slice(0, 10);
  const before = readFileSync(new URL(user, app), 'utf8');
  const after = before.replace(new RegExp(`/${file.replace('.', '\\.')}(\\?v=\\w+)?(?=['"])`, 'g'), `/${file}?v=${version}`);
  if (!after.includes(`/${file}?v=${version}`)) throw Error(`${user} does not load ${file}`);
  if (after === before) continue;
  if (process.argv.includes('--write')) writeFileSync(new URL(user, app), after); else stale.push(`${user} → ${file}`);
}
if (stale.length) { console.error('Stale addresses, run `npm run versions`: ' + stale.join(', ')); process.exit(1); }
