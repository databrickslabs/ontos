# ARF in Ontos · deck

A 22-slide, single-file deck on the Authority Resolution Framework in Ontos, with synced speaker notes. It tells the full story: one deterministic, auditable authority gate that any agent calls through the Ontos MCP server, rules in ODRL, decisions that cite a versioned policy and clause, relations bound to business objects that trigger automatically, and three interactive demos (trade promotion, production access, vendor award). Built with the advanced-viz skill; D3 is vendored in `assets/`, so nothing is fetched at view time.

The deck pitches the capability as lined up, not the current delivery state. Where the deck runs ahead of the code, it is recorded in [`STATUS-NOTES.md`](STATUS-NOTES.md) (internal; not for presenting).

Demo figures come from the engine: `scripts/derive.py` runs the Ontos resolver on the seeded demo pack plus a few synthetic variants and precomputes every demo state, so the verdicts on screen are the engine's own.

## Open

```bash
python3 -m http.server 8000     # from this folder
# http://localhost:8000/deck.html, then "Open speaker notes"
```

`deck.html` also opens directly from disk.

Keys:
- ← → (or Space, PageUp/PageDown) change slide; Home/End jump to the first or last slide.
- ↓ ↑ step through the states within a slide.
- 1–9 jump to a state within a slide.

## Rebuild

```bash
# 1. re-run the engine on the demo pack (needs the repo's hatch dev env, from the backend folder)
cd <worktree>/src/backend
hatch -e dev run python <deck>/scripts/derive.py --repo .     # writes data/arf_scenarios.json

# 2. assemble deck.html and speaker-notes.html from src/ and data/
cd <deck> && python3 scripts/assemble.py
```

`src/` holds the slide markup (`01-slides.html`), figure scripts (`03-viz.html`), CSS (`00-head.html`, `00b-extra.css`), the slide-engine runtime from the advanced-viz template (`02-runtime.html`), and the notes (`notes.js`, plus the notes shell).

## Verify

With the advanced-viz skill's scripts and a Python env that has `playwright` (Chromium installed) and `pillow`:

```bash
python <advanced-viz>/scripts/static_checks.py .                  # structure, titles, notes parity
python <advanced-viz>/scripts/check.py . --shots <outside-repo>   # every state at 1280x720, 1600x900, 1920x1080
```

The harness checks overflow and collisions, not empty space. `scripts/check_fill.py deck.html 1920 1080` (same env) lists panels that are more than 45% empty; run it at 1280x720 and 1920x1080.

Figures (`.fig`) are laid out at the 1280x720 design size and zoomed with the viewport (`--fig-scale`, capped at 1.5), so a figure keeps its proportions on large screens. Design and check at 1280x720 first.

Keep screenshots outside the repo.

## Sources

The ARF paper, the Authority Domain Model (ADM) specification v0.4, the ADM slide deck, GitHub issue #1294, and the ARF branches (`src/backend/src/controller/authority_resolution_manager.py`, `common/authority_rule.py`, `common/authority_resolution_dna.py`, `controller/authority_policy_manager.py`, `tools/authority_resolution.py`, `data/demo_data_arf.sql`).
