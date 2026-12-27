# Ontos · major features deck

A seven-slide, single-file HTML deck (plus speaker notes) built with the advanced-viz skill. Every number on screen is computed
from the repository: imports between backend modules, routes, `models/lifecycle.py`, `default_workflows.yaml`, the entity panel
matrix rule, the MCP tool registry and `feat` commits on `development`.

```bash
python -m http.server 8000            # open http://localhost:8000/deck.html, then "Open speaker notes"

# refresh the data after the code changes (needs pyyaml + networkx)
python scripts/extract_data.py ../../..          # writes data/ontos_data.json
python scripts/solve_layout.py --write deck.html  # re-solves layouts and embeds VIZ-DATA (~1 min)

# checks (advanced-viz skill scripts)
python $SKILL/scripts/static_checks.py .
python $SKILL/scripts/check.py . --shots /tmp/ontos-shots   # needs playwright + pillow
python scripts/solve_layout.py --check deck.html
```

`scripts/feature_map.py` maps module names to the 25 features; change it there, not in the deck.
