/* Scanner (public, 12 Dec 2026): textbook scans for India, US, Australia and crypto from the nightly public-data branch.
   Opens from the copy on the phone at once (Cache API) and refreshes in the background. */
'use strict';
const SRC = 'https://raw.githubusercontent.com/drsinghap81/blank-app/public-data/public/';
const MK = [['NSE', 'India'], ['US', 'US'], ['ASX', 'Australia'], ['CRYPTO', 'Crypto']];
const GROUPS = [['Strength', ['high52', 'near52', 'ath', 'template', 'rsleaders']], ['Setups', ['cup', 'tight', 'pull50', 'golden', 'volsurge', 'gapup']],
  ['Momentum', ['gainers', 'week', 'overbought', 'dip', 'losers', 'death']]];
const $ = (s, r = document) => r.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const S = { mk: null, data: {}, sort: 'rs', q: '' };
try { S.mk = localStorage.getItem('sc.mk'); } catch (e) { /* */ }
if (!MK.some(([k]) => k === S.mk)) S.mk = 'NSE';

/* ---------- data: phone copy first, network in the background ---------- */
async function cached(url) { try { const c = await caches.open('sc-data'); const m = await c.match(url); return m ? m.json() : null; } catch (e) { return null; } }
async function fresh(url) {
  const r = await fetch(url, { cache: 'no-cache' }); if (!r.ok) throw new Error(r.status === 404 ? 'not published yet' : 'HTTP ' + r.status);
  const t = await r.text(); try { const c = await caches.open('sc-data'); await c.put(url, new Response(t, { headers: { 'content-type': 'application/json' } })); } catch (e) { /* */ }
  return JSON.parse(t);
}
async function load(mk, onNew) {
  const url = SRC + mk + '.json'; const c = await cached(url);
  const p = fresh(url).then((d) => { if (!c || d.generated !== c.generated) onNew(d); return d; });
  if (c) { p.catch(() => {}); return c; }
  return p;
}
const chartC = {};
async function chart(mk, s) {
  const url = SRC + 'charts/' + mk + '/' + encodeURIComponent(s) + '.json';
  if (chartC[url]) return chartC[url];
  const c = await cached(url); if (c) { fresh(url).then((d) => { chartC[url] = d; }).catch(() => {}); return (chartC[url] = c); }
  return (chartC[url] = await fresh(url));
}

/* ---------- formatting ---------- */
const D = () => S.data[S.mk];
const loc = () => (S.mk === 'NSE' ? 'en-IN' : S.mk === 'ASX' ? 'en-AU' : 'en-US');
const px = (v) => { if (v == null) return '–'; const d = v >= 1000 ? 0 : v >= 10 ? 2 : v >= 1 ? 3 : 5; return v.toLocaleString(loc(), { maximumFractionDigits: d, minimumFractionDigits: Math.min(d, 2) }); };
const pc = (v, d = 1) => (v == null ? '–' : (v > 0 ? '+' : '') + v.toFixed(d) + '%');
const cls = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');
const scanOf = (id) => (D().scans || []).find((x) => x.id === id) || { id, name: id, how: '' };

/* ---------- views ---------- */
function nav() {
  $('#mk').innerHTML = MK.map(([k, n]) => `<button role="tab" aria-selected="${k === S.mk}" data-mk="${k}">${n}</button>`).join('');
  $('#mk').querySelectorAll('button').forEach((b) => b.addEventListener('click', () => { if (b.dataset.mk !== S.mk) { S.mk = b.dataset.mk; try { localStorage.setItem('sc.mk', S.mk); } catch (e) { /* */ } go(''); } }));
}
function skeleton() { $('#main').innerHTML = `<div class="weather"><div class="skel" style="height:70px"></div></div><div class="grid">${'<div class="skel"></div>'.repeat(8)}</div>`; }

function home() {
  const d = D(); const b = d.breadth; const up = b.up / Math.max(1, b.up + b.down) * 100;
  $('#asof').textContent = `${d.label} · ${new Date(d.asof).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })}`;
  const mood = b.above50 >= 60 ? 'Strong' : b.above50 >= 40 ? 'Mixed' : 'Weak';
  $('#main').innerHTML = `
    <section class="weather" aria-label="Market breadth">
      <div class="row"><span class="big">${mood}</span><span class="num">${b.n.toLocaleString()} names scanned</span></div>
      <div class="bar${b.above50 < 50 ? ' dn' : ''}" title="Share above their 50-day average"><i style="width:${b.above50}%"></i></div>
      <div class="duo num">
        <div><b>${b.above50}%</b><span>above 50-day</span></div>
        <div><b>${b.above200}%</b><span>above 200-day</span></div>
        <div><b class="up">${b.highs}</b><span>52-week highs</span></div>
        <div><b class="${up >= 50 ? 'up' : 'down'}">${Math.round(up)}%</b><span>up today</span></div>
      </div>
    </section>
    <form class="find" id="find" role="search"><input id="q" type="search" placeholder="Find a ${S.mk === 'CRYPTO' ? 'coin' : 'stock'}" autocomplete="off" aria-label="Find" value="${esc(S.q)}"></form>
    <div id="hits"></div>
    ${GROUPS.map(([g, ids]) => `<p class="sect">${g}</p><div class="grid">${ids.map((id) => { const s = scanOf(id); const n = (d.counts || {})[id] || 0;
      return `<button class="scan num${n ? '' : ' zero'}" data-scan="${id}"><b>${n}</b><span>${esc(s.name)}</span></button>`; }).join('')}</div>`).join('')}
    <p class="foot">End-of-day data, for learning and research only - not advice or a recommendation to buy or sell. Prices can be late or wrong; check with your broker before you trade.</p>`;
  $('#main').querySelectorAll('[data-scan]').forEach((b) => b.addEventListener('click', () => go(b.dataset.scan)));
  const q = $('#q'); const hits = () => { S.q = q.value.trim(); const box = $('#hits'); if (S.q.length < 1) { box.innerHTML = ''; return; }
    const Q = S.q.toUpperCase(); const L = d.rows.filter((r) => r.s.toUpperCase().startsWith(Q) || (r.n || '').toUpperCase().includes(Q)).slice(0, 12);
    box.innerHTML = L.length ? `<div class="rows" style="margin-bottom:12px">${L.map(row).join('')}</div>` : '<p class="empty">No match among liquid names.</p>'; wireRows(box, L); };
  q.addEventListener('input', hits); $('#find').addEventListener('submit', (e) => { e.preventDefault(); q.blur(); }); if (S.q) hits();
}

const SORTS = [['rs', 'RS'], ['ch', 'Day'], ['w', 'Week'], ['m', 'Month'], ['off', 'From high'], ['val', 'Traded']];
function row(r) {
  return `<button class="r" data-s="${esc(r.s)}"><span class="nm"><b>${esc(r.s)}</b><small>${esc(r.n || '')}${r.sec ? ' · ' + esc(r.sec) : ''}</small></span>
    <span class="px num">${px(r.c)}<small class="${cls(r.ch)}">${pc(r.ch, 2)}</small></span><span class="rs num${r.rs >= 90 ? ' top' : ''}" title="RS rating">${r.rs}</span></button>`;
}
function wireRows(box, L) { box.querySelectorAll('[data-s]').forEach((b) => b.addEventListener('click', () => openStock(L.find((r) => r.s === b.dataset.s)))); }
function list(id) {
  const d = D(); const s = scanOf(id);
  let L = d.rows.filter((r) => (r.t || []).includes(id));
  const k = S.sort; const asc = k === 'off' ? false : false;
  L.sort((a, b) => ((b[k] ?? -1e9) - (a[k] ?? -1e9)) * (asc ? -1 : 1));
  if (id === 'losers' && k === 'ch') L.reverse();
  $('#main').innerHTML = `<div class="list-head"><button class="back" id="bk">‹ Scans</button></div>
    <div class="list-head"><h2>${esc(s.name)}</h2><span class="num" style="color:var(--ink2)">${L.length}</span></div>
    <p class="how">${esc(s.how)}</p>
    <div class="sort" role="group" aria-label="Sort by">${SORTS.map(([k2, n]) => `<button aria-pressed="${k2 === k}" data-k="${k2}">${n}</button>`).join('')}</div>
    <div class="rows" id="rows">${L.length ? L.map(row).join('') : '<p class="empty">Nothing passes this scan today.</p>'}</div>`;
  $('#bk').addEventListener('click', () => go(''));
  $('#main').querySelectorAll('[data-k]').forEach((b) => b.addEventListener('click', () => { S.sort = b.dataset.k; list(id); }));
  wireRows($('#rows'), L); window.scrollTo(0, 0);
}

/* ---------- stock sheet ---------- */
let CH = null;
function weekly(c) {
  const out = { d: [], o: [], h: [], l: [], c: [], v: [] }; let key = null;
  c.d.forEach((d, i) => { const dt = new Date(d); const k = new Date(dt - ((dt.getUTCDay() + 6) % 7) * 864e5).toISOString().slice(0, 10);
    if (k !== key) { key = k; out.d.push(d); out.o.push(c.o[i]); out.h.push(c.h[i]); out.l.push(c.l[i]); out.c.push(c.c[i]); out.v.push(c.v[i]); }
    else { const j = out.d.length - 1; out.h[j] = Math.max(out.h[j], c.h[i]); out.l[j] = Math.min(out.l[j], c.l[i]); out.c[j] = c.c[i]; out.v[j] += c.v[i]; } });
  return out;
}
function draw(c, tf) {
  const el = $('#chart'); if (!el || !window.LightweightCharts) return;
  if (CH) { CH.remove(); CH = null; }
  const cs = getComputedStyle(document.documentElement); const col = (v) => cs.getPropertyValue(v).trim();
  CH = LightweightCharts.createChart(el, { height: 300, layout: { background: { color: 'transparent' }, textColor: col('--ink2'), fontFamily: 'Archivo, system-ui' },
    grid: { vertLines: { visible: false }, horzLines: { color: col('--line') } }, rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false }, handleScroll: false, handleScale: false });
  const x = tf === 'W' ? weekly(c) : c;
  const k = CH.addCandlestickSeries({ upColor: col('--up'), downColor: col('--down'), wickUpColor: col('--up'), wickDownColor: col('--down'), borderVisible: false });
  k.setData(x.d.map((d, i) => ({ time: d, open: x.o[i], high: x.h[i], low: x.l[i], close: x.c[i] })));
  const ma = (n, color) => { const s = CH.addLineSeries({ color, lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false }); const pts = [];
    for (let i = n - 1; i < x.c.length; i++) { let t = 0; for (let j = i - n + 1; j <= i; j++) t += x.c[j]; pts.push({ time: x.d[i], value: t / n }); } s.setData(pts); };
  if (tf === 'W') { ma(10, col('--accent')); ma(30, col('--hi')); } else { ma(50, col('--accent')); ma(200, col('--hi')); }
  const v = CH.addHistogramSeries({ priceScaleId: 'v', priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false });
  CH.priceScale('v').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  v.setData(x.d.map((d, i) => ({ time: d, value: x.v[i], color: x.c[i] >= x.o[i] ? 'rgba(11,125,85,.35)' : 'rgba(194,59,18,.35)' })));
  CH.timeScale().fitContent();
}
async function openStock(r) {
  if (!r) return; const sh = $('#sheet'); const d = D();
  const tags = (r.t || []).map((id) => `<button data-tag="${id}">${esc(scanOf(id).name)}</button>`).join('');
  const cup = r.cup ? `<div><span>Cup rim</span><b class="num">${px(r.cup.rim)}</b></div><div><span>Cup depth</span><b class="num">${r.cup.depth}% · ${r.cup.weeks} wk</b></div>` : '';
  $('#shBody').innerHTML = `<h3 id="shT">${esc(r.s)}</h3><p class="sub">${esc(r.n || '')}${r.sec ? ' · ' + esc(r.sec) : ''} · ${esc(d.label)}</p>
    <div class="row num" style="display:flex;gap:10px;align-items:baseline"><b style="font-size:26px">${px(r.c)}</b><span class="${cls(r.ch)}">${pc(r.ch, 2)} today</span></div>
    <div class="tf" role="group" aria-label="Timeframe"><button aria-pressed="true" data-tf="D">Daily · 50/200</button><button aria-pressed="false" data-tf="W">Weekly · 10/30</button></div>
    <div id="chart"><p class="empty">Loading chart…</p></div>
    <div class="kv num"><div><span>RS rating</span><b>${r.rs}</b></div><div><span>From 52-wk high</span><b>${pc(r.off)}</b></div><div><span>RSI(14)</span><b>${r.rsi}</b></div>
      <div><span>Week</span><b class="${cls(r.w)}">${pc(r.w)}</b></div><div><span>Month</span><b class="${cls(r.m)}">${pc(r.m)}</b></div><div><span>Year</span><b class="${cls(r.y)}">${pc(r.y, 0)}</b></div>
      <div><span>Traded / day</span><b>${r.val} ${esc(d.value_label.replace(/^[^ ]+ /, ''))}</b></div>${r.vx ? `<div><span>Volume vs avg</span><b>${r.vx}×</b></div>` : ''}${cup}</div>
    <div class="tags">${tags}</div>`;
  sh.classList.add('open'); sh.setAttribute('aria-hidden', 'false'); $('#shBody .x, .sheet .x').focus?.();
  sh.querySelectorAll('[data-tag]').forEach((b) => b.addEventListener('click', () => { closeSheet(); go(b.dataset.tag); }));
  try {
    const c = await chart(S.mk, r.s); if (!sh.classList.contains('open')) return;
    $('#chart').innerHTML = ''; draw(c, 'D');
    sh.querySelectorAll('[data-tf]').forEach((b) => b.addEventListener('click', () => { sh.querySelectorAll('[data-tf]').forEach((x) => x.setAttribute('aria-pressed', x === b)); draw(c, b.dataset.tf); }));
  } catch (e) { $('#chart').innerHTML = '<p class="empty">Chart only for names in today\'s scans.</p>'; }
}
function closeSheet() { const sh = $('#sheet'); sh.classList.remove('open'); sh.setAttribute('aria-hidden', 'true'); if (CH) { CH.remove(); CH = null; } }
document.addEventListener('click', (e) => { if (e.target.closest('[data-close]')) closeSheet(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeSheet(); });

/* ---------- routing ---------- */
function go(scan) { const h = '#' + S.mk + (scan ? '/' + scan : ''); if (location.hash !== h) location.hash = h; else route(); }
async function route() {
  const [mk, scan] = location.hash.replace(/^#/, '').split('/');
  if (mk && MK.some(([k]) => k === mk)) S.mk = mk;
  nav();
  if (!S.data[S.mk]) {
    skeleton(); const m = S.mk;
    try { S.data[m] = await load(m, (d) => { S.data[m] = d; if (S.mk === m && !$('#sheet').classList.contains('open')) route(); }); }
    catch (e) { $('#main').innerHTML = `<p class="empty">Couldn't load ${esc(m)} scans (${esc(e.message)}). Pull down or tap a market to try again.</p>`; return; }
    if (S.mk !== m) return;
  }
  if (scan) list(scan); else home();
}
window.addEventListener('hashchange', route);
route();
// warm the other markets quietly so switching is instant
setTimeout(() => MK.forEach(([k]) => { if (!S.data[k]) load(k, (d) => { S.data[k] = d; }).then((d) => { S.data[k] = S.data[k] || d; }).catch(() => {}); }), 1500);
if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});
