"""Flag panels that are mostly empty on each slide (the advanced-viz harness checks overflow, not underfill).

Usage: python scripts/check_fill.py <deck.html> <width> <height>   (needs playwright with chromium)
Prints one line per panel whose content ends before 55% of its height; no output means every panel is filled.
"""
import sys, asyncio
from playwright.async_api import async_playwright
DECK = sys.argv[1]; W, H = int(sys.argv[2]), int(sys.argv[3])
JS = r"""
() => {
  const slide = document.querySelector('.slide.active') || document.querySelector('.slide.is-active') || [...document.querySelectorAll('.slide')].find(s => getComputedStyle(s).visibility !== 'hidden' && s.getBoundingClientRect().width > 0 && getComputedStyle(s).opacity !== '0');
  if (!slide) return [];
  const out = [];
  slide.querySelectorAll('*').forEach(el => {
    const cs = getComputedStyle(el); const r = el.getBoundingClientRect();
    if (r.height < 160 || r.width < 120) return;
    const panel = (cs.backgroundColor !== 'rgba(0, 0, 0, 0)' || cs.boxShadow !== 'none') ;
    if (!panel) return;
    let maxB = r.top, any = false;
    const tw = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while (tw.nextNode()) { const t = tw.currentNode; if (!t.textContent.trim()) continue; const rg = document.createRange(); rg.selectNodeContents(t); for (const b of rg.getClientRects()) { if (b.height) { any = true; maxB = Math.max(maxB, b.bottom); } } }
    el.querySelectorAll('svg, canvas, img').forEach(g => { const b = g.getBoundingClientRect(); if (b.height > 4) { any = true; maxB = Math.max(maxB, b.bottom); } });
    const empty = (r.bottom - maxB) / r.height;
    if (empty > 0.45) out.push({cls: (el.id ? '#' + el.id + ' ' : '') + (el.className && el.className.baseVal === undefined ? el.className : ''), h: Math.round(r.height), empty: Math.round(empty * 100)});
  });
  return out;
}
"""
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(); pg = await b.new_page(viewport={'width': W, 'height': H})
        await pg.goto('file://' + DECK); await pg.wait_for_timeout(600)
        n = await pg.evaluate("document.querySelectorAll('.slide').length")
        for i in range(n):
            await pg.wait_for_timeout(450)
            sid = await pg.evaluate(f"document.querySelectorAll('.slide')[{i}].dataset.slideId")
            res = await pg.evaluate(JS)
            # dedupe by class
            seen = {}
            for r in res: seen.setdefault(r['cls'], r)
            for r in seen.values(): print(f"{i:02d} {sid:14s} {r['empty']:3d}% empty  h={r['h']:4d}  {r['cls']}")
            await pg.keyboard.press('ArrowRight')
        await b.close()
asyncio.run(main())
