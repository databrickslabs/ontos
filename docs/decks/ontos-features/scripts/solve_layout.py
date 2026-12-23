"""Pre-solve the Ontos feature network offline and embed everything the deck draws in its VIZ-DATA block.

Input is data/ontos_data.json (written by extract_data.py from the repository). Output adds two layouts
(base and community-grouped), degree, betweenness, greedy-modularity communities with Q, which features the
MCP tools reach, and the publication-request walk-through. Nothing is simulated in the browser.

Deterministic: fixed seed, sorted iteration, rounded output, sorted JSON keys. Re-running with the same
networkx version produces byte-identical JSON, so --check can guard the embedded block.

Usage (from the deck directory):
  python scripts/solve_layout.py                  # print JSON to stdout
  python scripts/solve_layout.py --write deck.html
  python scripts/solve_layout.py --check deck.html   # exit 1 if the embedded block is stale

Requires: networkx.
"""
import argparse
import json
import math
import pathlib
import random
import re
import sys

import networkx as nx

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from feature_map import feature_of  # noqa: E402

SEED = 7
W, H = 1000, 500
BOX = (78, 62, 922, 436)          # node centres; y < 40 is reserved for the stage key, the bottom band for group names
ITER = 7000
R = {'entity': 12, 'governance': 11, 'platform': 11, 'ai': 12}
CHAR_W = 6.6                      # mean glyph width at 12px, used only for the solver's label boxes
DATA = pathlib.Path(__file__).resolve().parent.parent / 'data' / 'ontos_data.json'
PUBLISH = 'publication-request-review'
STEP_FEATURE = {'validation': 'compliance', 'notification': 'notify', 'approval': 'approvals', 'entity_action': 'products'}


def label_box(p, label, kind):
    w = len(label) * CHAR_W + 8
    r = R[kind]
    return (p[0] - w / 2, p[1] + r + 3, p[0] + w / 2, p[1] + r + 18)


def orient(p, q, r):
    return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])


def crosses(a, b, c, d):
    return orient(a, b, c) * orient(a, b, d) < 0 and orient(c, d, a) * orient(c, d, b) < 0


def pt_seg(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L)) if L else 0.0
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def area(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def seg_hits_box(a, b, box, steps=12):
    return any(box[0] <= a[0] + (b[0] - a[0]) * t / steps <= box[2] and box[1] <= a[1] + (b[1] - a[1]) * t / steps <= box[3]
               for t in range(1, steps))


def cost(P, start, ids, kinds, labels, edges, panels=None):
    c = 0.0
    for i in range(len(edges)):
        a, b = edges[i]
        for j in range(i + 1, len(edges)):
            u, v = edges[j]
            if len({a, b, u, v}) == 4 and crosses(P[a], P[b], P[u], P[v]):
                c += 40
    boxes = {n: label_box(P[n], labels[n], kinds[n]) for n in ids}
    for n in ids:
        for a, b in edges:
            if n in (a, b):
                continue
            lim = R[kinds[n]] + 14
            d = pt_seg(P[n], P[a], P[b])
            if d < lim:
                c += (lim - d) ** 2 * 3
            if seg_hits_box(P[a], P[b], boxes[n]):
                c += 30
    for i, n in enumerate(ids):
        for m in ids[i + 1:]:
            d = math.hypot(P[n][0] - P[m][0], P[n][1] - P[m][1])
            if d < 70:
                c += (70 - d) ** 2
            c += area(boxes[n], boxes[m]) * 4
            rm, rn = R[kinds[m]] + 4, R[kinds[n]] + 4
            c += area(boxes[n], (P[m][0] - rm, P[m][1] - rm, P[m][0] + rm, P[m][1] + rm)) * 4
            c += area(boxes[m], (P[n][0] - rn, P[n][1] - rn, P[n][0] + rn, P[n][1] + rn)) * 4
    for n in ids:
        bx = boxes[n]
        if bx[0] < 8 or bx[2] > W - 8 or bx[3] > H - 6:
            c += 400
        if panels and (bx[0] < panels[n][0] + 4 or bx[2] > panels[n][2] - 4 or bx[3] > panels[n][3] - 2):
            c += 400
        c += ((P[n][0] - start[n][0]) ** 2 + (P[n][1] - start[n][1]) ** 2) * 0.004
    return c


def anneal(start, kinds, labels, edges, bounds, seed, panels=None):
    rng = random.Random(seed)
    ids = sorted(start)
    cur, best = dict(start), dict(start)
    cc = cb = cost(cur, start, ids, kinds, labels, edges, panels)
    for it in range(ITER):
        temp = 30.0 * (1 - it / ITER) + 0.2
        n = ids[rng.randrange(len(ids))]
        step = 30 * (1 - it / ITER) + 3
        x0, y0, x1, y1 = bounds[n]
        old = cur[n]
        cur[n] = (min(x1, max(x0, old[0] + rng.uniform(-step, step))), min(y1, max(y0, old[1] + rng.uniform(-step, step))))
        nc = cost(cur, start, ids, kinds, labels, edges, panels)
        if nc < cc or rng.random() < math.exp((cc - nc) / temp):
            cc = nc
            if nc < cb:
                cb, best = nc, dict(cur)
        else:
            cur[n] = old
    return best


def fit(pos, box):
    xs, ys = [p[0] for p in pos.values()], [p[1] for p in pos.values()]
    sx = (box[2] - box[0]) / ((max(xs) - min(xs)) or 1)
    sy = (box[3] - box[1]) / ((max(ys) - min(ys)) or 1)
    return {n: (box[0] + (p[0] - min(xs)) * sx, box[1] + (p[1] - min(ys)) * sy) for n, p in pos.items()}


def crossings(P, edges):
    return sum(1 for i in range(len(edges)) for j in range(i + 1, len(edges))
               if len({*edges[i], *edges[j]}) == 4 and crosses(P[edges[i][0]], P[edges[i][1]], P[edges[j][0]], P[edges[j][1]]))


def solve():
    src = json.loads(DATA.read_text())
    F = src['features']
    ids = sorted(F)
    kinds = {n: F[n]['kind'] for n in ids}
    labels = {n: F[n]['label'] for n in ids}
    edges = [(a, b) for a, b, _ in src['featureEdges']]
    weight = {(a, b): w for a, b, w in src['featureEdges']}
    G = nx.Graph()
    G.add_nodes_from(ids)
    G.add_weighted_edges_from(sorted((a, b, w) for a, b, w in src['featureEdges']))

    spring = nx.spring_layout(G, seed=SEED, k=1.1, iterations=400, weight=None)
    start = fit({n: (float(spring[n][0]), float(spring[n][1])) for n in ids}, BOX)
    base = anneal(start, kinds, labels, edges, {n: BOX for n in ids}, SEED)

    comms = [sorted(c) for c in nx.community.greedy_modularity_communities(G, weight='weight')]
    comms.sort(key=lambda c: (-len(c), c[0]))
    q = nx.community.modularity(G, comms, weight='weight')
    comm_of = {n: k for k, c in enumerate(comms) for n in c}
    # community layout: one column per community, width proportional to its size, each group laid out inside its column
    span = BOX[2] - BOX[0] + 40
    x = BOX[0] - 20
    # every column is at least MIN_COL wide so a two-node group still fits its labels; the rest is shared by size
    MIN_COL = 190
    small = [len(c) for c in comms if span * len(c) / len(ids) < MIN_COL]
    rest = span - MIN_COL * len(small)
    big_total = sum(len(c) for c in comms if span * len(c) / len(ids) >= MIN_COL)
    widths = [MIN_COL if span * len(c) / len(ids) < MIN_COL else rest * len(c) / big_total for c in comms]
    cstart, cbounds, cells, panels = {}, {}, [], {}
    for ci, group in enumerate(comms):
        w = widths[ci]
        cell = [round(x + 4), BOX[1] - 22, round(w - 8), BOX[3] - BOX[1] + 52]
        cells.append(cell)
        inner = (x + 4 + 72, BOX[1], x + w - 4 - 72, BOX[3] - 6)
        if inner[0] > inner[2]:
            inner = ((inner[0] + inner[2]) / 2,) * 1 + (BOX[1],) + ((inner[0] + inner[2]) / 2, BOX[3] - 6)
        panels.update({n: (cell[0], cell[1], cell[0] + cell[2], cell[1] + cell[3]) for n in group})
        Hc = nx.Graph()   # explicit graph, not G.subgraph(): subgraph views iterate small node sets in hash order
        Hc.add_nodes_from(group)
        Hc.add_edges_from(sorted((a, b) for a, b in edges if a in group and b in group))
        sub = nx.spring_layout(Hc, seed=SEED + ci, k=1.3, iterations=300) if len(group) > 1 else {group[0]: (0.0, 0.0)}
        cpos = fit({n: (float(sub[n][0]), float(sub[n][1])) for n in group}, inner) if len(group) > 1 else {group[0]: ((inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2)}
        cstart.update(cpos)
        cbounds.update({n: inner for n in group})
        x += w
    comm_layout = anneal(cstart, kinds, labels, edges, cbounds, SEED + 100, panels)
    outside = [n for n in ids if not (panels[n][0] <= label_box(comm_layout[n], labels[n], kinds[n])[0]
                                      and label_box(comm_layout[n], labels[n], kinds[n])[2] <= panels[n][2])]

    btw = nx.betweenness_centrality(G, normalized=True)
    deg = dict(G.degree())

    reach = {}
    for t in src['tools']:
        f = feature_of(t['module'])
        if f:
            reach[f] = reach.get(f, 0) + 1

    wf = next(w for w in src['workflows'] if w['id'] == PUBLISH)
    flow = [{'step': 'Request publication', 'type': 'trigger', 'feature': 'products', 'name': wf['trigger']}] + [
        {'step': s['name'], 'type': s['type'], 'feature': STEP_FEATURE[s['type']], 'name': s['id'],
         'who': s.get('approvers') or s.get('recipients')} for s in wf['path']]
    flow_feats = [f['feature'] for f in flow]
    hops = [[flow_feats[i], flow_feats[i + 1]] for i in range(len(flow_feats) - 1)]

    rnd = lambda P: {n: [round(P[n][0]), round(P[n][1])] for n in ids}
    return {
        'nodes': [{'id': n, 'label': labels[n], 'kind': kinds[n]} for n in ids],
        'edges': [[a, b] for a, b in edges],
        'weight': {f'{a}>{b}': w for (a, b), w in sorted(weight.items())},
        'layout': {'base': rnd(base), 'comm': rnd(comm_layout)},
        'metrics': {
            'degree': {n: deg[n] for n in ids},
            'betweenness': {n: round(btw[n], 3) for n in ids},
            'community': {n: comm_of[n] for n in ids},
            'communities': comms,
            'communityCells': cells,
            'modularity': round(q, 3),
        },
        'reach': dict(sorted(reach.items())),
        'publish': {'workflow': wf['name'], 'trigger': wf['trigger'], 'entities': wf['entities'], 'flow': flow, 'hops': hops},
        'source': src['source'], 'edgeMin': src['featureEdgeMin'], 'importsCounted': src['importsCounted'],
        'endpoints': src['endpoints'], 'lifecycle': src['lifecycle'], 'workflows': src['workflows'],
        'matrix': src['matrix'], 'tools': src['tools'], 'timeline': src['timeline'],
        'solver': {'seed': SEED, 'iterations': ITER, 'viewBox': [W, H], 'labelsOutsidePanels': outside,
                   'crossings': {'base': crossings(base, edges), 'comm': crossings(comm_layout, edges)}},
    }


BEGIN, END = '/* VIZ-DATA:BEGIN */', '/* VIZ-DATA:END */'


def embedded(text):
    m = re.search(re.escape(BEGIN) + r'(.*?)' + re.escape(END), text, re.S)
    return m.group(1) if m else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument('--write', metavar='DECK', help='replace the VIZ-DATA block in DECK')
    g.add_argument('--check', metavar='DECK', help='fail if the VIZ-DATA block in DECK differs from a fresh solve')
    args = ap.parse_args()
    data = solve()
    blob = json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    s = data['solver']['crossings']
    print(f'solved: {len(data["nodes"])} nodes, {len(data["edges"])} edges, {len(data["metrics"]["communities"])} communities, '
          f'Q={data["metrics"]["modularity"]}, crossings base {s["base"]} / comm {s["comm"]}', file=sys.stderr)
    if data['solver']['labelsOutsidePanels']:
        sys.exit(f'layout rejected: labels outside their group panel: {data["solver"]["labelsOutsidePanels"]} '
                 '(change SEED or the panel margins and re-run)')
    if not (args.write or args.check):
        print(blob)
        return
    path = pathlib.Path(args.write or args.check)
    text = path.read_text()
    old = embedded(text)
    if old is None:
        sys.exit(f'{path}: no {BEGIN} … {END} block')
    if args.check:
        if old != blob:
            sys.exit(f'{path}: embedded VIZ-DATA is stale; run --write')
        print(f'{path}: embedded VIZ-DATA matches a fresh solve', file=sys.stderr)
        return
    path.write_text(text.replace(BEGIN + old + END, BEGIN + blob + END, 1))
    print(f'{path}: VIZ-DATA written ({len(blob)} bytes)', file=sys.stderr)


if __name__ == '__main__':
    main()
