"""Pre-solve the pitch deck's illustrative knowledge graph offline and embed it in the deck's VIZ-DATA block.

The graph is a sample retail company: business concepts, data products, data contracts and the columns they
describe, joined by semantic links. Output: two layouts (base and community-grouped), degree, betweenness,
greedy-modularity communities with Q, meaning gaps, and the "ask by meaning" walk-through. Nothing is simulated
in the browser.

Deterministic: fixed seed, sorted iteration, rounded output, sorted JSON keys. Re-running with the same
networkx version produces byte-identical JSON, so --check can guard the embedded block.

Usage (from the deck directory):
  python scripts/solve_layout.py --write deck.html
  python scripts/solve_layout.py --check deck.html   # exit 1 if the embedded block is stale

Requires: networkx.
"""
import argparse
import json
import math
import random
import re
import sys
import pathlib

import networkx as nx

SEED = 5
W, H = 1000, 500
BOX = (78, 62, 922, 436)          # node centres; y < 40 is reserved for the stage key, the bottom band for group names
ITER = 7000
R = {'concept': 13, 'product': 13, 'contract': 11, 'column': 8}
CHAR_W = 6.6                      # mean glyph width at 12px, used only for the solver's label boxes

CONCEPTS = {'k_customer': 'Customer', 'k_order': 'Order', 'k_product': 'Product', 'k_revenue': 'Revenue', 'k_store': 'Store', 'k_supplier': 'Supplier'}
PRODUCTS = {'p_c360': 'Customer 360', 'p_sales': 'Sales performance', 'p_supply': 'Supply health'}
CONTRACTS = {'c_profile': 'Customer profile', 'c_orders': 'Orders', 'c_revenue': 'Daily revenue', 'c_deliveries': 'Supplier deliveries', 'c_stores': 'Store master'}
COLUMNS = {'customer_id': 'customer_id', 'email': 'email', 'loyalty_tier': 'loyalty_tier', 'order_total': 'order_total', 'sku': 'sku',
           'session_id': 'session_id', 'net_revenue': 'net_revenue', 'store_id': 'store_id', 'supplier_id': 'supplier_id', 'delivery_date': 'delivery_date'}
PACKAGES = [('p_c360', 'c_profile'), ('p_sales', 'c_orders'), ('p_sales', 'c_revenue'),
            ('p_supply', 'c_deliveries'), ('p_supply', 'c_stores')]
SCHEMA = [('c_profile', 'customer_id'), ('c_profile', 'email'), ('c_profile', 'loyalty_tier'), ('c_orders', 'order_total'), ('c_orders', 'sku'),
          ('c_orders', 'session_id'), ('c_revenue', 'net_revenue'), ('c_revenue', 'store_id'), ('c_stores', 'store_id'),
          ('c_deliveries', 'supplier_id'), ('c_deliveries', 'delivery_date'), ('c_deliveries', 'sku')]
LINKS = [('k_customer', 'c_profile'), ('k_customer', 'customer_id'), ('k_customer', 'email'), ('k_order', 'c_orders'), ('k_order', 'order_total'),
         ('k_product', 'sku'), ('k_revenue', 'c_revenue'), ('k_revenue', 'net_revenue'), ('k_store', 'c_stores'), ('k_store', 'store_id'),
         ('k_supplier', 'c_deliveries'), ('k_supplier', 'supplier_id')]
RELATES = [('k_order', 'k_customer'), ('k_order', 'k_product'), ('k_revenue', 'k_order'), ('k_order', 'k_store'), ('k_supplier', 'k_product')]
ASK = {'question': 'Which data shows revenue by store?', 'concepts': ['k_revenue', 'k_store']}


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


def build():
    kinds = {**{k: 'concept' for k in CONCEPTS}, **{k: 'product' for k in PRODUCTS}, **{k: 'contract' for k in CONTRACTS}, **{k: 'column' for k in COLUMNS}}
    labels = {**CONCEPTS, **PRODUCTS, **CONTRACTS, **COLUMNS}
    rel = {**{e: 'packages' for e in PACKAGES}, **{e: 'schema' for e in SCHEMA}, **{e: 'link' for e in LINKS}, **{e: 'relates' for e in RELATES}}
    edges = sorted(rel)
    return kinds, labels, edges, rel


def solve():
    kinds, labels, edges, rel = build()
    ids = sorted(kinds)
    G = nx.Graph()
    G.add_nodes_from(ids)
    G.add_edges_from(edges)

    spring = nx.spring_layout(G, seed=SEED, k=1.0, iterations=400)
    start = fit({n: (float(spring[n][0]), float(spring[n][1])) for n in ids}, BOX)
    base = anneal(start, kinds, labels, edges, {n: BOX for n in ids}, SEED)

    comms = [sorted(c) for c in nx.community.greedy_modularity_communities(G)]
    comms.sort(key=lambda c: (-len(c), c[0]))
    q = nx.community.modularity(G, comms)
    comm_of = {n: k for k, c in enumerate(comms) for n in c}
    span, x = BOX[2] - BOX[0] + 40, BOX[0] - 20
    widths = [span * len(c) / len(ids) for c in comms]
    cstart, cbounds, cells, panels = {}, {}, [], {}
    for ci, group in enumerate(comms):
        w = widths[ci]
        cells.append([round(x + 4), BOX[1] - 22, round(w - 8), BOX[3] - BOX[1] + 52])
        cell = cells[-1]
        inner = (x + 4 + 62, BOX[1], x + w - 4 - 62, BOX[3] - 6)
        panels.update({n: (cell[0], cell[1], cell[0] + cell[2], cell[1] + cell[3]) for n in group})
        Hc = nx.Graph()   # explicit graph, not G.subgraph(): subgraph views iterate small node sets in hash order
        Hc.add_nodes_from(group)
        Hc.add_edges_from(sorted((a, b) for a, b in edges if a in group and b in group))
        sub = nx.spring_layout(Hc, seed=SEED + ci, k=1.3, iterations=300)
        cstart.update(fit({n: (float(sub[n][0]), float(sub[n][1])) for n in group}, inner))
        cbounds.update({n: inner for n in group})
        x += w
    comm_layout = anneal(cstart, kinds, labels, edges, cbounds, SEED + 100, panels)
    outside = [n for n in ids if not (panels[n][0] <= label_box(comm_layout[n], labels[n], kinds[n])[0]
                                      and label_box(comm_layout[n], labels[n], kinds[n])[2] <= panels[n][2])]

    btw = nx.betweenness_centrality(G, normalized=True)
    deg = dict(G.degree())
    # Meaning: which concepts each contract carries, directly or through one of its columns.
    linked = {n: sorted({a for a, b in LINKS if b == n}) for n in ids}
    meaning = {c: sorted(set(linked[c]) | {k for cc, col in SCHEMA if cc == c for k in linked[col]}) for c in CONTRACTS}
    unlinked_cols = sorted(c for c in COLUMNS if not linked[c])
    unlinked_concepts = sorted(k for k in CONCEPTS if not any(a == k for a, _ in LINKS))
    # Ask by meaning: contracts that carry every asked concept, then the products that package them.
    hit_contracts = sorted(c for c, ks in meaning.items() if all(k in ks for k in ASK['concepts']))
    hit_products = sorted({p for p, c in PACKAGES if c in hit_contracts})
    via = {c: sorted(col for cc, col in SCHEMA if cc == c and linked[col] and set(linked[col]) & set(ASK['concepts'])) for c in hit_contracts}
    reach = {k: sorted(nx.single_source_shortest_path_length(G, k, cutoff=2)) for k in CONCEPTS}

    rnd = lambda P: {n: [round(P[n][0]), round(P[n][1])] for n in ids}
    return {
        'nodes': [{'id': n, 'label': labels[n], 'kind': kinds[n]} for n in ids],
        'edges': [[a, b] for a, b in edges],
        'rel': {f'{a}>{b}': r for (a, b), r in sorted(rel.items())},
        'layout': {'base': rnd(base), 'comm': rnd(comm_layout)},
        'metrics': {'degree': {n: deg[n] for n in ids}, 'betweenness': {n: round(btw[n], 3) for n in ids},
                    'community': {n: comm_of[n] for n in ids}, 'communities': comms, 'communityCells': cells, 'modularity': round(q, 3)},
        'meaning': meaning, 'unlinkedColumns': unlinked_cols, 'unlinkedConcepts': unlinked_concepts, 'reach2': reach,
        'ask': {**ASK, 'contracts': hit_contracts, 'products': hit_products, 'via': via},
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
    blob = json.dumps(data, sort_keys=True, separators=(",", ":"))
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
