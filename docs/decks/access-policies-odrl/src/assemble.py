"""Assemble deck.html: head + markup, the advanced-viz template runtime (core + engine), slide scripts."""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE = Path.home() / ".claude/skills/advanced-viz/templates/deck.html"
t = TEMPLATE.read_text(encoding="utf-8").splitlines(keepends=True)
start = next(i for i, l in enumerate(t) if "Core runtime: config, theme" in l) - 1
end = next(i for i, l in enumerate(t) if "Data: the solver block" in l) - 2
runtime = "".join(t[start:end + 1])
assert runtime.lstrip().startswith("<script>") and runtime.rstrip().endswith("</script>"), "template runtime moved"
runtime = runtime.replace("'advanced-viz-starter-deck'", "'ontos-access-policies-odrl'")
runtime = runtime.replace("'advanced-viz-starter-slide'", "'ontos-access-policies-odrl-slide'")
runtime = runtime.replace("'advanced-viz-starter-notes'", "'ontos-access-policies-odrl-notes'")
outline = """const OUTLINE = [
      ['Opening',  [['Cover', [0]]]],
      ['ODRL',     [['Rule', [1]]]],
      ['Ontos',    [['Wiring', [2]], ['Verdicts', [3]]]],
      ['Delivery', [['Release', [4]], ['Ledger', [5]]]],
      ['Close',    [['Next', [6]]]],
    ];"""
runtime, n = re.subn(r"const OUTLINE = \[.*?\n    \];", outline, runtime, count=1, flags=re.S)
assert n == 1, "OUTLINE not found"
# In-slide step keys, as in ../ontos-pitch/deck.html: ↓ ↑ step through the active slide's state
# buttons, 1–9 jump to one; ← → still change slides. A synthetic click runs the same handler as a
# mouse click, so captions, aria-pressed and motion stay identical.
KEYS = """    // Sub-steps: ↓ and ↑ move through the active slide's step buttons, 1–9 jump to one; ← and → still change slides.
    // A synthetic click runs the same handler as a mouse click, so captions, aria-pressed and motion stay identical.
    const stepButtons = () => [...slides[index].querySelectorAll('button[aria-pressed]')];
    function stepBy(d) {
      const b = stepButtons(), i = b.findIndex(x => x.getAttribute('aria-pressed') === 'true');
      if (b.length && i + d >= 0 && i + d < b.length) b[i + d].click();
    }
    document.addEventListener('keydown', ev => {
      if (swallowsKey(ev.target, ev.key)) return;
      if (['ArrowRight', 'PageDown', ' ', 'ArrowLeft', 'PageUp', 'Home', 'End', 'ArrowDown', 'ArrowUp'].includes(ev.key)) ev.preventDefault();
    });
    document.addEventListener('keyup', ev => {
      if (swallowsKey(ev.target, ev.key) || ev.metaKey || ev.ctrlKey || ev.altKey) return;
      const isStep = ['ArrowRight', 'PageDown', ' ', 'ArrowLeft', 'PageUp', 'ArrowDown', 'ArrowUp'].includes(ev.key), now = Date.now();
      if (isStep && (ev.repeat || now - lastNavAt < 180)) return;
      if (isStep) lastNavAt = now;
      if (ev.key === 'ArrowDown') stepBy(1);
      else if (ev.key === 'ArrowUp') stepBy(-1);
      else if (/^[1-9]$/.test(ev.key)) stepButtons()[Number(ev.key) - 1]?.click();
      else if (['ArrowRight', 'PageDown', ' '].includes(ev.key)) show(index + 1);
      else if (['ArrowLeft', 'PageUp'].includes(ev.key)) show(index - 1);
      else if (ev.key === 'Home') show(0);
      else if (ev.key === 'End') show(slides.length - 1);
    });
"""
runtime, n = re.subn(r"    document\.addEventListener\('keydown'.*?(?=    document\.addEventListener\('touchstart')", lambda _: KEYS, runtime, count=1, flags=re.S)
assert n == 1, "key handlers not found in the template runtime"
old = Path(sys.argv[1]).read_text(encoding="utf-8") if len(sys.argv) > 1 and Path(sys.argv[1]).exists() else ""
data = re.search(r"/\* VIZ-DATA:BEGIN \*/.*?/\* VIZ-DATA:END \*/", old, re.S)
slides = (HERE / "03-slides.html").read_text(encoding="utf-8")
if data:  # keep the computed block across re-assembly
    slides = slides.replace("/* VIZ-DATA:BEGIN */{}/* VIZ-DATA:END */", data.group(0))
out = (HERE / "01-head.html").read_text(encoding="utf-8") + "\n" + runtime + "\n" + slides
Path(sys.argv[1]).write_text(out, encoding="utf-8")
print(f"assembled {len(out)} bytes")
