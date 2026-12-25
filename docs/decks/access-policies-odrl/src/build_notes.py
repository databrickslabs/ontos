"""Build speaker-notes.html from the advanced-viz template notes and src/notes.js (same OUTLINE as the deck)."""
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
t = (Path.home() / ".claude/skills/advanced-viz/templates/speaker-notes.html").read_text(encoding="utf-8")
t = t.replace("<title>Speaker notes · Starter deck</title>", "<title>Speaker notes · Access Policies in Ontos</title>")
t = t.replace("const CHANNEL = 'advanced-viz-starter-deck';", "const CHANNEL = 'ontos-access-policies-odrl';")
t = t.replace("const STORAGE_KEY = 'advanced-viz-starter-slide';", "const STORAGE_KEY = 'ontos-access-policies-odrl-slide';")
outline = """const OUTLINE = [
    ['Opening',  [['Cover', [0]]]],
    ['ODRL',     [['Rule', [1]]]],
    ['Ontos',    [['Wiring', [2]], ['Verdicts', [3]]]],
    ['Delivery', [['Release', [4]], ['Ledger', [5]]]],
    ['Close',    [['Next', [6]]]],
  ];"""
t, n = re.subn(r"const OUTLINE = \[.*?\n  \];", lambda _: outline, t, count=1, flags=re.S)
assert n == 1
notes = (HERE / "notes.js").read_text(encoding="utf-8")
t, n = re.subn(r"/\* NOTES:START \*/.*?/\* NOTES:END \*/", lambda _: "/* NOTES:START */\n" + notes + "  /* NOTES:END */", t, count=1, flags=re.S)
assert n == 1
# No blowout module in this deck: drop its notes fence, keep the hook state the harness reads.
t, n = re.subn(r"\n  <!-- BO:NOTES START -->.*?<!-- BO:NOTES END -->\n", "\n  <script>window.__notesBo = { open: false };</script>\n", t, count=1, flags=re.S)
assert n == 1
(HERE.parent / "speaker-notes.html").write_text(t, encoding="utf-8")
print("notes built")
