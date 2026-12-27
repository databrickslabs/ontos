import json, pathlib, re, shutil, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from slides import main_html
from notes import NOTES

B = pathlib.Path(__file__).parent
DECKS = B.resolve().parent.parent  # docs/decks
SRC = DECKS / 'ontos-pitch'
OUT = DECKS / 'ontos-ontologies'
OUT.mkdir(parents=True, exist_ok=True)
shutil.copytree(SRC / 'assets', OUT / 'assets', dirs_exist_ok=True)
base = (SRC / 'deck.html').read_text()

def cut(s, a, b=None):
    i = s.index(a)
    return s[i:] if b is None else s[i:s.index(b, i)]

OUTLINE = """    const OUTLINE = [
      ['Opening',   [['Cover', [0]]]],
      ['Basics',    [['What it is', [1]], ['Open standards', [2]]]],
      ['In Ontos',  [['Semantic links', [3]], ['Builder and mapper', [4]]]],
      ['Method',    [['Domain slice', [5]], ['Overlay', [6]]]],
      ['Discovery', [['Semantic discovery', [7]]]],
      ['Beyond',    [['Iceberg', [8]], ['Rules', [9]], ['Actions and authority', [10]], ['Access policies', [11]], ['Pipelines', [12]], ['Agents', [13]]]],
      ['Close',     [['Get started', [14]]]],
    ];"""

CSS = """    /* ── ontology deck figures: controls · stage · caption band ── */
    .sf { grid-template-rows: 38px minmax(0, 1fr) 58px; }
    .controls .bo-launch { margin-left: 10px; }

    /* ── 14 discussion ── */
    [data-slide-id="start"] .content.fill { grid-template-rows: auto auto auto minmax(0, 1fr); }
"""
disc = cut(base, '    .close-line {', '    @media (hover: hover) { .ps-card')

head = base[:base.index('    /* ── 02 matrix + drawer ── */')]
head = head.replace('<title>Ontos · data products, contracts and meaning</title>', '<title>Ontos · ontologies for data governance</title>')
css_tail = cut(base, '    /* ── Position rail', '  </style>')
body_open = cut(base, '  </style>', '    <!-- 00 · Opening')
chrome = cut(base, '  </main>', '  <script>\n  /* ───────── Core runtime')
runtime = cut(base, '  <script>\n  /* ───────── Core runtime', '  <script>\n  /* ───────── Data:')
runtime = runtime.replace("channel: 'ontos-pitch-deck'", "channel: 'ontos-onto-deck'").replace("storageKey: 'ontos-pitch-slide'", "storageKey: 'ontos-onto-slide'") \
                 .replace("notesWindow: 'ontos-pitch-notes'", "notesWindow: 'ontos-onto-notes'")
runtime = re.sub(r"    const OUTLINE = \[.*?\n    \];", OUTLINE, runtime, count=1, flags=re.S)
bo = cut(base, '  <!-- BO:JS START -->', '  /* Blowout: asking by meaning')
bo = bo.replace("const need = { d3: typeof d3, COL: typeof COL, NET: typeof NET, T: typeof T, svgIn: typeof svgIn, netShape: typeof netShape, list: typeof list, illusTag: typeof illusTag };",
                "const need = { d3: typeof d3, COL: typeof COL, T: typeof T, svgIn: typeof svgIn, list: typeof list, illusTag: typeof illusTag, fillText: typeof fillText };")
assert 'fillText: typeof fillText' in bo
bo = bo.replace("Host contract, asserted below: d3, COL, NET, T, DUR, svgIn, halo, illusTag, netShape, NODE_R,\n     KIND_FILL, list, word, plural, window.DECK_CFG.",
                "Host contract, asserted below: d3, COL, T, DUR, svgIn, illusTag, fillText, list, plural, window.DECK_CFG.")
deck = (head + CSS + disc + css_tail + body_open + main_html() + '\n' + chrome + runtime
        + (B / 'viz1.js').read_text() + '\n' + (B / 'viz2.js').read_text() + '\n'
        + bo + (B / 'bo_flow.js').read_text() + '  </script>\n  <!-- BO:JS END -->\n\n  <script>window.__deckBoot();</script>\n</body>\n</html>\n')
(OUT / 'deck.html').write_text(deck)

# ── notes
nb = (SRC / 'speaker-notes.html').read_text()
nb = nb.replace('<title>Speaker notes · Ontos pitch</title>', '<title>Speaker notes · Ontos ontologies</title>')
nb = nb.replace("const CHANNEL = 'ontos-pitch-deck';", "const CHANNEL = 'ontos-onto-deck';").replace("const STORAGE_KEY = 'ontos-pitch-slide';", "const STORAGE_KEY = 'ontos-onto-slide';")
nb = re.sub(r"  const OUTLINE = \[.*?\n  \];", '\n'.join(l[2:] for l in OUTLINE.split('\n')), nb, count=1, flags=re.S)
def js(x):
    if isinstance(x, str):
        return "'" + x.replace('\\', '\\\\').replace("'", "\\'") + "'"
    return '[' + ', '.join(js(v) for v in x) + ']'
entries = ''.join(f"""    {{
      id: '{i}',
      title: {js(t)},
      onscreen: {js(o)},
      cues: {js(c)},
      say: {js(s)},
      bullets: [
        ['Purpose', {js(p)}],
        ['Key nuance', {js(k)}],
        ['Discovery', {js(d)}],
        ['How to demo live', {js(h)}],
      ],
      transition: {js(tr)},
    }},
""" for i, t, o, c, s, p, k, d, h, tr in NOTES)
a, b = nb.index('/* NOTES:START */'), nb.index('/* NOTES:END */')
nb = nb[:a] + '/* NOTES:START */\n  const NOTES = [\n' + entries + '  ];\n  ' + nb[b:]
sys.path.insert(0, str(B))
FL_BEATS = re.findall(r"\['(\w+)', '([^']*)', '((?:[^'\\]|\\.)*)'\],", (B / 'bo_flow.js').read_text().split('beats: [', 1)[1].split('],\n    };', 1)[0])
bo_notes = "    const BO_NOTES = {\n      ask: {\n        title: 'How a question becomes products',\n        beats: [\n" + ''.join(
    f"          [{js(n)}, {js(x.replace(chr(92) + chr(39), chr(39)))}],\n" for n, _, x in FL_BEATS) + "        ],\n      },\n"
a, b = nb.index('    const BO_NOTES = {'), nb.index('    };\n    const CMD_KEY')
nb = nb[:a] + bo_notes + nb[b:]
(OUT / 'speaker-notes.html').write_text(nb)
print('assembled', len(deck), 'bytes deck,', len(NOTES), 'notes,', len(FL_BEATS), 'blowout beats')
