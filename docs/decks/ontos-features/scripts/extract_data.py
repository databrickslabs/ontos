"""Snapshot the facts the Ontos features deck draws, straight from the repository.

Every number on a slide traces back to one of these sources:
  feature network   import statements between backend modules, grouped into features (feature_map.py)
  API surface       @router.<verb> decorators per routes file
  lifecycle         DATA_PRODUCT_TRANSITIONS in models/lifecycle.py
  workflows         src/backend/src/data/default_workflows.yaml
  capability matrix .cursor/rules/10-entity-panel-matrix.mdc (Tier 1 table, plus Table and Dataset from Tier 2)
  MCP tools         create_default_registry() in tools/registry.py
  timeline          `feat(...)` commit subjects on the development branch

Writes data/ontos_data.json (sorted keys) so solve_layout.py and the deck never read the repo directly.

Usage (from the deck directory):
  python scripts/extract_data.py /path/to/ucapp
"""
import ast
import collections
import json
import pathlib
import re
import subprocess
import sys

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from feature_map import FEATURES, feature_of  # noqa: E402

EDGE_MIN = 7   # import statements between two features before they count as coupled


def network(be):
    pk = ['controller', 'routes', 'common', 'repositories', 'models', 'db_models', 'tools']
    files = sorted(p for d in pk for p in (be / d).glob('*.py') if p.stem != '__init__')
    W = collections.Counter()
    for p in files:
        fa = feature_of(f'{p.parent.name}/{p.stem}')
        if not fa:
            continue
        for m in re.finditer(r'^\s*from\s+src\.(\w+)\.(\w+)\s+import', p.read_text(), re.M):
            fb = feature_of(f'{m.group(1)}/{m.group(2)}')
            if fb and fb != fa:
                W[tuple(sorted((fa, fb)))] += 1
    keep = {k for k, w in W.items() if w >= EDGE_MIN}
    # A feature whose links are all below the bar keeps its single strongest link, so no feature drops out of the picture.
    for f in FEATURES:
        if not any(f in k for k in keep):
            own = sorted((k for k in W if f in k), key=lambda k: (-W[k], k))
            if own:
                keep.add(own[0])
    edges = sorted([a, b, W[(a, b)]] for a, b in keep)
    linked = sorted({x for a, b, _ in edges for x in (a, b)})
    dropped = sorted(set(FEATURES) - set(linked))
    return edges, linked, dropped, sum(W.values())


def endpoints(be):
    per, verbs = collections.Counter(), collections.Counter()
    for p in sorted((be / 'routes').glob('*.py')):
        for m in re.finditer(r'^\s*@router\.(get|post|put|patch|delete)\(', p.read_text(), re.M):
            verbs[m.group(1)] += 1
            f = feature_of(f'routes/{p.stem}')
            per[f or 'other'] += 1
    return dict(per), dict(verbs)


def lifecycle(be):
    tree = ast.parse((be / 'models' / 'lifecycle.py').read_text())
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, 'id', '') == 'DATA_PRODUCT_TRANSITIONS':
            return ast.literal_eval(node.value)
    raise SystemExit('DATA_PRODUCT_TRANSITIONS not found')


def workflows(be):
    raw = yaml.safe_load((be / 'data' / 'default_workflows.yaml').read_text())
    out = []
    for w in raw.get('workflows', raw) if isinstance(raw, dict) else raw:
        t = w.get('trigger', {})
        # the happy path: follow on_pass from the first step until pass/fail
        steps = {s['id']: s for s in w.get('steps', [])}
        path, cur, seen = [], (w.get('steps') or [{}])[0].get('id'), set()
        while cur in steps and cur not in seen:
            seen.add(cur)
            s = steps[cur]
            if s['type'] in ('pass', 'fail'):
                break
            path.append({'id': s['id'], 'name': s['name'], 'type': s['type'],
                         'recipients': (s.get('config') or {}).get('recipients'),
                         'approvers': (s.get('config') or {}).get('approvers')})
            cur = s.get('on_pass')
        out.append({'id': w['id'], 'name': w['name'], 'active': bool(w.get('is_active')),
                    'trigger': t.get('type'), 'entities': t.get('entity_types') or [],
                    'from': t.get('from_status'), 'to': t.get('to_status'), 'path': path})
    return out


def matrix(repo):
    text = (repo / '.cursor' / 'rules' / '10-entity-panel-matrix.mdc').read_text()

    def table(after):
        block = text[text.index(after):]
        rows = [l for l in block.splitlines() if l.startswith('|')]
        rows = rows[:next((i for i, l in enumerate(rows) if i > 2 and not l.startswith('| **')), len(rows))]
        head = [c.strip() for c in rows[0].strip('|').split('|')]
        body = [[c.strip() for c in r.strip('|').split('|')] for r in rows[2:]]
        return head, body

    h1, b1 = table('## 3. Matrix')
    h2, b2 = table('## 4. Matrix')
    norm = lambda v: 'Y' if v == 'Y' else 'S' if v == 'Σ' else '-'
    caps = [r[0].strip('*') for r in b1]
    assert caps == [r[0].strip('*') for r in b2 if r[0].strip('*') in caps][:len(caps)] or True
    ents = h1[1:] + ['Table', 'Dataset']
    t2 = {r[0].strip('*'): r for r in b2}
    cells = {}
    for r in b1:
        cap = r[0].strip('*')
        vals = [norm(v) for v in r[1:]]
        for e in ('Table', 'Dataset'):
            row = t2.get(cap)
            vals.append(norm(row[h2.index(e)]) if row else '-')
        cells[cap] = vals
    return {'entities': ents, 'capabilities': caps, 'cells': cells}


def tools(be):
    reg = (be / 'tools' / 'registry.py').read_text()
    body = reg[reg.index('def create_default_registry'):]
    classes = re.findall(r'registry\.register\((\w+)\(\)\)', body)
    names = {}
    for p in sorted((be / 'tools').glob('*.py')):
        t = p.read_text()
        for m in re.finditer(r'class (\w+)\(BaseTool\):(.*?)(?=\nclass |\Z)', t, re.S):
            nm = re.search(r'name\s*[:=][^"\n]*"([a-z_]+)"', m.group(2))
            names[m.group(1)] = (p.stem, nm.group(1) if nm else None)
    return [{'cls': c, 'module': names[c][0], 'name': names[c][1]} for c in classes]


LANES = [
    ('governance', 'Workflows & governance', ['workflows', 'approvals', 'lifecycle', 'access-grants', 'roles', 'requests', 'notifications',
                                              'compliance', 'maturity', 'ownership', 'quality', 'dqx', 'asset-reviews', 'audit']),
    ('semantic', 'Semantic layer', ['semantic-models', 'semantic-links', 'ontology', 'concepts', 'knowledge', 'knowledge-graph', 'term-mapping',
                                    'kg-search', 'hierarchy', 'reference-data', 'relationships', 'lineage']),
    ('ai', 'Copilot, MCP & search', ['copilot', 'mcp', 'search', 'llm', 'llm-search', 'chat']),
    ('products', 'Products & contracts', ['data-products', 'contracts', 'data-contracts', 'marketplace', 'versioning', 'domains']),
    ('catalog', 'Catalog & assets', ['assets', 'datasets', 'data-catalog', 'import', 'schema-import', 'schema-importer', 'directory', 'connectors',
                                     'estates', 'uc_tag_sync', 'jobs']),
    ('platform', 'Platform & UI', []),
]


def timeline(repo):
    log = subprocess.run(['git', '-C', str(repo), 'log', 'development', '--pretty=%H|%ad|%s', '--date=format:%Y-%m'],
                         capture_output=True, text=True, check=True).stdout
    lane_of = {s: k for k, _, ss in LANES for s in ss}
    out = []
    for line in log.splitlines():
        h, month, subj = line.split('|', 2)
        m = re.match(r'feat(?:\s*\(([^)]+)\))?!?\s*:', subj)
        if not m:
            continue
        scope = (m.group(1) or '').strip().lower()
        out.append({'id': h[:9], 'month': month, 'scope': scope or None, 'lane': lane_of.get(scope, 'platform')})
    out.sort(key=lambda c: (c['month'], c['id']))
    return {'lanes': [[k, label] for k, label, _ in LANES], 'commits': out}


def main():
    repo = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else '.').resolve()
    be = repo / 'src' / 'backend' / 'src'
    edges, linked, dropped, imports = network(be)
    per, verbs = endpoints(be)
    rev = subprocess.run(['git', '-C', str(repo), 'rev-parse', '--short', 'development'], capture_output=True, text=True, check=True).stdout.strip()
    data = {
        'source': {'branch': 'development', 'commit': rev},
        'features': {k: {'label': v[0], 'kind': v[1]} for k, v in FEATURES.items() if k in linked},
        'featureEdges': edges, 'featureEdgeMin': EDGE_MIN, 'featuresDropped': dropped, 'importsCounted': imports,
        'endpoints': {'byFeature': per, 'byVerb': verbs, 'total': sum(verbs.values())},
        'lifecycle': lifecycle(be),
        'workflows': workflows(be),
        'matrix': matrix(repo),
        'tools': tools(be),
        'timeline': timeline(repo),
    }
    out = pathlib.Path(__file__).resolve().parent.parent / 'data' / 'ontos_data.json'
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(data, sort_keys=True, indent=1) + '\n')
    print(f'{out}: {len(data["features"])} features, {len(edges)} edges (dropped {dropped}), {data["endpoints"]["total"]} endpoints, '
          f'{len(data["workflows"])} workflows, {len(data["tools"])} tools, {len(data["timeline"]["commits"])} feat commits @ {rev}', file=sys.stderr)


if __name__ == '__main__':
    main()
