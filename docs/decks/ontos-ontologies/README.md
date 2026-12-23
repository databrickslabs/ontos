# Ontos · ontologies for data governance

Fifteen slides that teach, lightly, what an ontology is and then walk from the first win, semantic discovery, to the uses that
automate governance: semantic links with inheritance and write-back, the ontology builder and mapper, the domain-slice method,
overlaying industry and upper ontologies, discovery (with a "how a question becomes products" blowout), and below the waterline
rules (SHACL), actions, authority, access policies (ODRL), marketplaces, pipeline validation and agents via MCP.

Every use shows its real status in Ontos (today, in progress, exploring); examples are illustrative and tagged on screen.

```bash
python -m http.server 8000                     # open http://localhost:8000/deck.html, then "Open speaker notes"
python $SKILL/scripts/static_checks.py .
node scripts/review.mjs . /tmp/ontos-onto-review   # interim browser review: every state and blowout beat, 3 viewports
```

`scripts/` holds the sources the deck was first assembled from (`slides.py`, `viz1.js`, `viz2.js`, `bo_flow.js`, `notes.py`,
`assemble.py`, which splices them into the pitch deck's runtime). After that first assembly `deck.html` and `speaker-notes.html`
are the source of truth; edit them directly.
