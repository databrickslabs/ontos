"""Assemble deck.html and speaker-notes.html from src/ parts and data/arf_scenarios.json.

The runtime (core helpers and the slide engine) comes from the advanced-viz template, copied
into src/02-runtime.html and src/11-notes-script.html; this script changes only the channel
names, the OUTLINE and the notes entries, and embeds the derived data.

Usage: python3 scripts/assemble.py            (from the deck folder)
"""
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
SRC = HERE / "src"

OUTLINE = """const OUTLINE = [
      ['Opening',   [['Cover', [0]]]],
      ['Problem',   [['Today', [1]], ['Service', [2]], ['Tuple', [3]]]],
      ['Gate',      [['Request', [4]], ['Two agents', [5]], ['Conditional', [6]]]],
      ['Rule',      [['ODRL', [7]]]],
      ['Policy',    [['Versions', [8]], ['Authoring', [9]]]],
      ['Affirm',    [['Maturity', [10]]]],
      ['Lifecycle', [['Events', [11]]]],
      ['Measure',   [['Divergence', [12]], ['Activation', [13]]]],
      ['Monitor',   [['Audit', [14]], ['Objects', [15]]]],
      ['Automate',  [['Triggers', [16]], ['Chains', [17]]]],
      ['Demos',     [['Trade', [18]], ['Access', [19]], ['Vendor', [20]]]],
      ['Close',     [['Close', [21]]]],
    ];"""


def replace_outline(text: str, indent: str) -> str:
    body = OUTLINE.replace("\n", "\n" + indent)
    text, n = re.subn(r"const OUTLINE = \[.*?\n\s*\];", body, text, count=1, flags=re.S)
    assert n == 1, "OUTLINE not found"
    return text


def build_deck(data_json: str) -> str:
    head = (SRC / "00-head.html").read_text(encoding="utf-8")
    extra = (SRC / "00b-extra.css").read_text(encoding="utf-8")
    slides = (SRC / "01-slides.html").read_text(encoding="utf-8")
    runtime = (SRC / "02-runtime.html").read_text(encoding="utf-8")
    viz = (SRC / "03-viz.html").read_text(encoding="utf-8")
    runtime = replace_outline(runtime, "    ")
    viz = viz.replace("/* ARF-DATA:BEGIN */ const ARF = {}; /* ARF-DATA:END */",
                      "/* ARF-DATA:BEGIN */ const ARF = " + data_json + "; /* ARF-DATA:END */")
    assert "const ARF = {}" not in viz, "data placeholder not replaced"
    tail = "  <script>window.__deckBoot();</script>\n</body>\n</html>\n"
    return head + extra + "  </style>\n</head>\n<body>\n" + slides + "\n" + runtime + "\n" + viz + "\n" + tail


def build_notes() -> str:
    head = (SRC / "10-notes-head.html").read_text(encoding="utf-8")
    script = (SRC / "11-notes-script.html").read_text(encoding="utf-8")
    notes = (SRC / "notes.js").read_text(encoding="utf-8")
    script = script.replace("<!-- BO:NOTES END -->\n", "").replace("<!-- BO:NOTES START -->\n", "")
    script = script.replace("const CHANNEL = 'advanced-viz-starter-deck';", "const CHANNEL = 'ontos-arf-deck';")
    script = script.replace("const STORAGE_KEY = 'advanced-viz-starter-slide';", "const STORAGE_KEY = 'ontos-arf-slide';")
    script = replace_outline(script, "  ")
    start = script.index("/* NOTES:START */") + len("/* NOTES:START */")
    end = script.index("/* NOTES:END */")
    script = script[:start] + "\n" + notes.rstrip() + "\n  " + script[end:]
    return head + script


def main():
    data = json.loads((HERE / "data" / "arf_scenarios.json").read_text(encoding="utf-8"))
    data_json = json.dumps(data, ensure_ascii=False)
    (HERE / "deck.html").write_text(build_deck(data_json), encoding="utf-8")
    (HERE / "speaker-notes.html").write_text(build_notes(), encoding="utf-8")
    print("wrote deck.html and speaker-notes.html")


if __name__ == "__main__":
    main()
