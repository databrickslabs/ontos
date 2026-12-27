// Interim deck review (stand-in for advanced-viz check.py): every state, every blowout beat, three viewports.
// Usage: node review.mjs <deckDir> <shotsDir> [slideIdx,...]
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
// Playwright from the repo's frontend (docs/decks/<deck>/scripts -> src/frontend)
const require = createRequire(new URL('../../../../src/frontend/package.json', import.meta.url));
const { chromium } = require('playwright');

const [dir, shots, only] = process.argv.slice(2);
const ONLY = only ? only.split(',').map(Number) : null;
fs.mkdirSync(shots, { recursive: true });
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.txt': 'text/plain' };
const server = http.createServer((req, res) => {
  const f = path.join(dir, decodeURIComponent(req.url.split('?')[0].split('#')[0]));
  fs.readFile(f, (e, b) => { if (e) { res.writeHead(404); res.end(); } else { res.writeHead(200, { 'content-type': TYPES[path.extname(f)] || 'application/octet-stream' }); res.end(b); } });
}).listen(8765);

const VPS = [[1280, 720], [1600, 900], [1920, 1080]];
const findings = [];
const audit = async (page, root, where) => page.evaluate(([root, where]) => {
  const out = [];
  const host = document.querySelector(root);
  const opac = el => { let o = 1; for (let e = el; e && e.nodeType === 1; e = e.parentElement) { const cs = getComputedStyle(e); o *= Number(cs.opacity); if (cs.visibility === 'hidden' || cs.display === 'none') return 0; } return o; };
  // clipping: overflow-hidden boxes whose content is larger than the box
  host.querySelectorAll('*').forEach(el => {
    if (el.closest('svg')) return;
    const cs = getComputedStyle(el);
    if (!/hidden|clip/.test(cs.overflow + cs.overflowX + cs.overflowY) || !el.textContent.trim() || opac(el) < 0.3) return;
    if (el.scrollHeight > el.clientHeight + 2 || el.scrollWidth > el.clientWidth + 2)
      out.push(`${where}: clipped <${el.tagName.toLowerCase()} class="${el.className}" id="${el.id}"> ${el.scrollWidth}x${el.scrollHeight} > ${el.clientWidth}x${el.clientHeight} "${el.textContent.trim().slice(0, 50)}"`);
  });
  const h2 = host.querySelector('h2');
  if (h2) { const lh = parseFloat(getComputedStyle(h2).lineHeight); const n = Math.round(h2.getBoundingClientRect().height / lh); if (n > 2) out.push(`${where}: h2 has ${n} lines`); }
  // SVG text overlaps
  const texts = [...host.querySelectorAll('svg text')].filter(t => opac(t) >= 0.5 && t.textContent.trim()).map(t => ({ t, r: t.getBoundingClientRect() })).filter(x => x.r.width > 0);
  for (let i = 0; i < texts.length; i++) for (let j = i + 1; j < texts.length; j++) {
    const a = texts[i].r, b = texts[j].r;
    const ix = Math.min(a.right, b.right) - Math.max(a.left, b.left), iy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    if (ix > 2 && iy > 2) out.push(`${where}: svg text overlap "${texts[i].t.textContent.slice(0, 30)}" × "${texts[j].t.textContent.slice(0, 30)}"`);
  }
  // SVG text leaving its svg
  host.querySelectorAll('svg').forEach(svg => {
    const R = svg.getBoundingClientRect();
    svg.querySelectorAll('text').forEach(t => { if (opac(t) < 0.5) return; const r = t.getBoundingClientRect(); if (r.width && (r.left < R.left - 1 || r.right > R.right + 1 || r.top < R.top - 1 || r.bottom > R.bottom + 1)) out.push(`${where}: svg text outside its svg "${t.textContent.slice(0, 30)}"`); });
  });
  return out;
}, [root, where]);

const browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true });
for (const [w, h] of VPS) {
  const page = await browser.newPage({ viewport: { width: w, height: h } });
  const errs = [];
  page.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  page.on('pageerror', e => errs.push(String(e)));
  await page.goto('http://localhost:8765/deck.html#1');
  await page.waitForFunction(() => window.__deckReady === true, null, { timeout: 15000 });
  const n = await page.evaluate(() => document.querySelectorAll('.deck > .slide').length);
  for (let i = 0; i < n; i++) {
    if (ONLY && !ONLY.includes(i)) continue;
    await page.evaluate(i => { location.hash = `#${i + 1}`; }, i);
    await page.waitForTimeout(700);
    const sel = `.deck > .slide:nth-child(${i + 1})`;
    const btns = await page.$$(`${sel} button[aria-pressed]`);
    const list = btns.length ? btns : [null];
    for (let k = 0; k < list.length; k++) {
      if (list[k]) { await list[k].click(); await page.waitForTimeout(950); }
      findings.push(...await audit(page, sel, `${w} s${i} b${k}`));
      if (w !== 1600) await page.screenshot({ path: `${shots}/${w}-s${i}-b${k}.png` });
      // blowout launchers visible in this state
      const launch = await page.$(`${sel} [data-bo-launch]:not([hidden])`);
      if (launch) {
        await launch.click();
        await page.waitForTimeout(500);
        const beats = await page.evaluate(() => window.bo.current() && window.bo.meta(window.bo.current().id).beats.length);
        for (let b = 0; b < beats; b++) {
          if (b) { await page.keyboard.press('ArrowRight'); await page.waitForTimeout(1900); }
          findings.push(...await audit(page, '#bo-overlay', `${w} s${i} b${k} bo beat${b}`));
          if (w !== 1600) await page.screenshot({ path: `${shots}/${w}-s${i}-p${k}-beat${b}.png` });
        }
        await page.keyboard.press('Escape');
        await page.waitForTimeout(400);
        if (await page.evaluate(() => window.bo.isOpen())) findings.push(`${w} s${i}: blowout did not close`);
      }
    }
  }
  const st = await page.evaluate(() => window.bo?.selfTest());
  if (st?.length) findings.push(...st.map(x => `${w} selfTest: ${x}`));
  findings.push(...errs.map(e => `${w} console: ${e}`));
  await page.close();
}
await browser.close();
server.close();
console.log(findings.length ? findings.join('\n') : 'review: 0 findings');
console.log(`${findings.length} finding(s)`);
