// Summarize cors-log/cors-evidence.jsonl and say which theory the data supports.
import { readFileSync } from 'node:fs';
const rows = readFileSync(new URL('../cors-log/cors-evidence.jsonl', import.meta.url), 'utf8')
  .trim().split('\n').filter(Boolean).map((l) => JSON.parse(l)).filter((r) => r.outcome !== 'not-seen');
if (!rows.length) { console.log('no samples yet'); process.exit(0); }

const pad = (s, n) => String(s ?? '-').padEnd(n);
console.log(pad('time', 25) + pad('pop', 12) + pad('outcome', 14) + pad('x-cache', 22) + pad('cf', 9) + pad('age', 6) + pad('acao', 40) + 'corsError');
for (const r of rows) console.log(pad(r.at, 25) + pad(r.pop, 12) + pad(r.outcome, 14) + pad(r.xCache, 22) + pad(r.cfCacheStatus, 9) + pad(r.age, 6) + pad(r.acao, 40) + (r.corsError ?? ''));

const ok = rows.filter((r) => r.outcome === 'ok');
const blocked = rows.filter((r) => r.outcome === 'cors-blocked');
const okWithAcao = ok.filter((r) => r.acao);
const blockedNoAcao = blocked.filter((r) => !r.acao);
const byPop = Object.groupBy(rows, (r) => r.pop ?? '?');
const flippingPops = Object.entries(byPop).filter(([, rs]) => new Set(rs.map((r) => r.outcome)).size > 1);

console.log(`\n${rows.length} samples: ${ok.length} ok (${okWithAcao.length} with ACAO), ${blocked.length} CORS-blocked (${blockedNoAcao.length} without ACAO)`);
console.log(`edges: ${Object.keys(byPop).join(', ')}; edges that flipped: ${flippingPops.map(([p]) => p).join(', ') || 'none'}`);

// Both outcomes on one edge only supports the cache theory if they happened close
// together (within ~2 cache lifetimes, max-age=3600). Days apart is just as well
// explained by the origin being added to the allowlist in between.
const WINDOW_MS = 2 * 3600 * 1000;
let closest = null; // smallest gap between a blocked and an ok sample on the same edge
for (const b of blocked) for (const o of ok) {
  if ((b.pop ?? '?') !== (o.pop ?? '?')) continue;
  const gap = Math.abs(new Date(b.at) - new Date(o.at));
  if (!closest || gap < closest.gap) closest = { gap, pop: b.pop ?? '?' };
}
const headersMatch = okWithAcao.length === ok.length && blockedNoAcao.length === blocked.length;
const cfHitBlocked = blocked.filter((r) => /^hit$/i.test(r.cfCacheStatus ?? '')).length;

if (ok.length === 0) {
  console.log('\nVERDICT: always blocked, never any ACAO -> origin is simply not allowed (no cache effect observed).');
} else if (blocked.length === 0) {
  console.log('\nVERDICT: never blocked in this window -> keep sampling across more cache refreshes.');
} else if (!headersMatch) {
  console.log('\nVERDICT: mixed results not cleanly explained by the cache; inspect the table above.');
} else if (closest && closest.gap <= WINDOW_MS) {
  console.log(`\nVERDICT: cache theory supported. Edge ${closest.pop} served responses with and without ACAO`);
  console.log(`${Math.round(closest.gap / 60000)} min apart, and every outcome matches the header. A CDN layer is caching`);
  console.log('CORS headers without keying on Origin. Fix: add Origin to the cache key or use a response headers policy.');
  if (cfHitBlocked) console.log(`${cfHitBlocked}/${blocked.length} blocked samples were cf-cache-status HIT -> check the Cloudflare cache too.`);
} else {
  const hrs = closest ? (closest.gap / 3600000).toFixed(1) : null;
  console.log('\nVERDICT: inconclusive. Every outcome matches the header, but the nearest blocked and ok samples');
  console.log(hrs ? `on the same edge are ${hrs}h apart.` : 'were never on the same edge.');
  console.log('That fits the cache theory, and equally a CORS allowlist change in between.');
  console.log('Run scripts/cors-watch.sh for a few hours to catch a flip across a cache refresh.');
}
