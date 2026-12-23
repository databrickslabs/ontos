# Ontos · sales pitch deck

Eleven slides for prospects and business stakeholders: why Ontos, Ontos as a catalog of catalogs that goes further, the
six personas with a workflow blowout each, products and contracts, the value chain, the managed lifecycle, the marketplace, the knowledge layer, what comes next, and a
pilot plan. All examples use one illustrative retail company and are tagged on screen; no code internals.

```bash
python -m http.server 8000                         # open http://localhost:8000/deck.html, then "Open speaker notes"
python scripts/solve_layout.py --write deck.html   # after editing the sample knowledge graph in the script (needs networkx)
python scripts/gen_wf.py .                         # after editing the persona workflows in scripts/wf_data.py (deck + notes)
node scripts/review.mjs . /tmp/ontos-pitch-review   # interim browser review: every state and blowout beat, 3 viewports
python $SKILL/scripts/static_checks.py .
python $SKILL/scripts/check.py . --shots /tmp/ontos-pitch-shots   # needs playwright + pillow
```
