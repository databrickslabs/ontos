"""Write the persona workflow blowouts into deck.html (BO:JS fence) and their beats into speaker-notes.html (BO:NOTES fence).
Idempotent: replaces the block between the WF markers if present."""
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from wf_data import WF

deck_dir = pathlib.Path(sys.argv[1])
BEGIN, END = '  /* WF:BEGIN */', '  /* WF:END */'

data = {k: {'title': v['title'], 'beats': v['beats'], 'edges': v['edges'],
            'nodes': [n[:6] + [bool(n[6]) if len(n) > 6 else False] for n in v['nodes']]} for k, v in WF.items()}

JS = BEGIN + """
  /* Blowouts: each persona's workflow as three swimlanes (the persona, Ontos, the platforms), lit beat by beat.
     A token travels the connected path of the current beat; future steps stay as ghosts so the geometry never moves. */
  (() => {
    if (!window.bo || typeof PS === 'undefined') return;
    const WF = """ + json.dumps(data, ensure_ascii=False, separators=(',', ':')) + """;
    const VB = [1000, 500], LANE0 = 92, LY = i => 24 + i * 158, LH = 150, BH = 100, GAP = 28;
    PS.forEach(p => {
      const wf = WF[p.id];
      if (!wf) { console.error(`wf: no workflow for persona ${p.id}`); return; }
      const ncols = d3.max(wf.nodes, n => n[2]) + 1, cw = (VB[0] - LANE0 - 8) / ncols, bw = cw - GAP;
      const N = wf.nodes.map(([id, lane, col, beat, label, sub, next]) => ({ id, lane, col, beat, label, sub, next,
        x: LANE0 + cw * col + GAP / 2, y: LY(lane) + (LH - BH) / 2 }));
      const byId = Object.fromEntries(N.map(n => [n.id, n]));
      const LANES = [p.name, 'Ontos', 'UC and other platforms'];
      const laneCol = () => [COL.cat[p.col], COL.accent, COL.cat[2]];
      const ABBR = [p.av, 'ON', 'UC'];
      // Orthogonal routes: straight within a lane or a column; otherwise an elbow through the gap after the source column.
      const E = wf.edges.map(([a, b]) => {
        const s = byId[a], t = byId[b], beat = Math.max(s.beat, t.beat);
        const scy = s.y + BH / 2, tcy = t.y + BH / 2;
        let pts;
        if (s.col === t.col) pts = s.lane < t.lane ? [[s.x + bw / 2, s.y + BH], [t.x + bw / 2, t.y]] : [[s.x + bw / 2, s.y], [t.x + bw / 2, t.y + BH]];
        else if (s.lane === t.lane) pts = [[s.x + bw, scy], [t.x, tcy]];
        else { const gx = s.x + bw + GAP / 2; pts = [[s.x + bw, scy], [gx, scy], [gx, tcy], [t.x, tcy]]; }
        return { id: `${a}>${b}`, a, b, beat, pts };
      });
      const segHitsBox = (p1, p2, n) => {
        const x0 = Math.min(p1[0], p2[0]), x1 = Math.max(p1[0], p2[0]), y0 = Math.min(p1[1], p2[1]), y1 = Math.max(p1[1], p2[1]);
        return x1 > n.x + 1 && x0 < n.x + bw - 1 && y1 > n.y + 1 && y0 < n.y + BH - 1;
      };
      claim(E.every(e => N.every(n => n.id === e.a || n.id === e.b || e.pts.slice(1).every((q, i) => !segHitsBox(e.pts[i], q, n)))),
        `wf-${p.id}: no connector crosses a step box`);
      claim(wf.beats.every((_, b) => N.some(n => n.beat === b)) && N.every(n => n.beat < wf.beats.length), `wf-${p.id}: every beat lights at least one step`);
      claim(wf.beats.map(x => x[0]).join() === p.flow.join(), `wf-${p.id}: the persona card previews the same steps as the workflow`);
      claim(E.every(e => byId[e.a].col <= byId[e.b].col && byId[e.b].col - byId[e.a].col <= 1), `wf-${p.id}: connectors only run forward to the next column`);
      // The token's path in a beat: the first new connector, then each new connector that continues from where it ended.
      const chain = b => {
        const fresh = E.filter(e => e.beat === b), out = [];
        for (const e of fresh) if (!out.length || out.at(-1).b === e.a) out.push(e);
        return out;
      };
      const counts = b => {
        const lit = N.filter(n => n.beat <= b);
        return { k: [0, 1, 2].map(l => lit.filter(n => n.lane === l && !n.next).length), next: lit.filter(n => n.next).length };
      };
      window.bo.define(`wf-${p.id}`, {
        name: `${p.name} workflow`, prov: 'stated', viewBox: VB, beats: wf.beats.map(x => x[0]),
        crumb: `Personas · ${p.name} workflow`,
        title: wf.title,
        lead: `Three lanes: what the ${p.name.toLowerCase()} does, what Ontos does for them, and what lands in Unity Catalog and other platforms. Dashed steps are next on the roadmap.`,
        build(svg) {
          const LC = laneCol();
          const lanes = svg.append('g');
          LANES.forEach((name, i) => {
            lanes.append('rect').attr('x', 0).attr('y', LY(i)).attr('width', VB[0]).attr('height', LH).attr('rx', 12).attr('fill', COL.grid).attr('opacity', 0.55);
            lanes.append('rect').attr('x', 0).attr('y', LY(i)).attr('width', 5).attr('height', LH).attr('rx', 2).attr('fill', LC[i]);
            const t = lanes.append('text').attr('x', 16).attr('y', LY(i) + LH / 2 - 8).attr('fill', COL.ink);
            fillText(t, name, { size: 12.5, minSize: 10.5, maxW: LANE0 - 22, maxLines: 3, weight: 700 });
          });
          illusTag(svg, VB[0] - 6, 14, 'Illustrative workflow');
          const ghosts = svg.append('g').selectAll('path').data(E, e => e.id).join('path').attr('fill', 'none')
            .attr('d', e => d3.line()(e.pts)).attr('stroke', COL.faint).attr('stroke-width', 1.4).attr('stroke-dasharray', '2 4');
          const ink = svg.append('g').selectAll('path').data(E, e => e.id).join('path').attr('fill', 'none').attr('d', e => d3.line()(e.pts)).attr('stroke-width', 2.2);
          ink.each(function (e) { e.len = this.getTotalLength(); }).attr('stroke-dasharray', e => `${e.len} ${e.len}`).attr('stroke-dashoffset', e => e.len);
          const heads = svg.append('g').selectAll('path').data(E, e => e.id).join('path').attr('d', 'M-9,-5 L0,0 L-9,5 z')
            .attr('transform', e => { const [p1, p2] = e.pts.slice(-2); return `translate(${p2}) rotate(${Math.atan2(p2[1] - p1[1], p2[0] - p1[0]) * 180 / Math.PI})`; });
          const nodes = svg.append('g').selectAll('g').data(N, n => n.id).join('g').attr('transform', n => `translate(${n.x},${n.y})`);
          nodes.append('rect').attr('width', bw).attr('height', BH).attr('rx', 10).attr('fill', n => d3.color(LC[n.lane]).copy({ opacity: 0.16 }))
            .attr('stroke', n => LC[n.lane]).attr('stroke-width', 1.4).attr('stroke-dasharray', n => (n.next ? '5 4' : null));
          const hl = nodes.append('rect').attr('x', -4).attr('y', -4).attr('width', bw + 8).attr('height', BH + 8).attr('rx', 13).attr('fill', 'none')
            .attr('stroke', COL.hot).attr('stroke-width', 2.4);
          nodes.each(function (n) {
            const g = d3.select(this);
            const lab = fillText(g.append('text').attr('x', 10).attr('y', 21).attr('fill', COL.ink), n.label, { size: 13, minSize: 11, lineH: 1.2, maxW: bw - 20, maxLines: 2, weight: 700 });
            const ll = lab.selectAll('tspan').size(), ls = Number(lab.attr('font-size'));
            fillText(g.append('text').attr('x', 10).attr('y', 21 + (ll - 1) * ls * 1.2 + 18).attr('fill', COL.muted), n.sub, { size: 11, minSize: 9.5, lineH: 1.25, maxW: bw - 20, maxLines: 3 });
            if (n.next) g.append('text').attr('class', 'mono').attr('x', bw).attr('y', -7).attr('text-anchor', 'end').attr('font-size', 10).attr('font-weight', 700)
              .attr('letter-spacing', '.08em').attr('fill', COL.muted).text('NEXT');
          });
          const token = svg.append('circle').attr('r', 6.5).attr('fill', COL.hot).attr('stroke', COL.stage).attr('stroke-width', 2.5);
          const along = (e, t) => { const q = ink.filter(x => x === e).node().getPointAtLength(t * e.len); return `translate(${q.x},${q.y})`; };
          return {
            paint(b, animate) {
              const ch = chain(b), order = new Map(ch.map((e, i) => [e, i]));
              const delayOf = e => (animate && order.has(e) ? order.get(e) * DUR.move : 0);
              T(nodes, animate, DUR.fade).attr('opacity', n => (n.beat <= b ? 1 : 0.16));
              T(hl, animate, DUR.fade).attr('opacity', n => (n.beat === b ? 1 : 0));
              ghosts.attr('opacity', e => (e.beat <= b ? 0 : 1));
              ink.attr('stroke', e => (e.beat === b ? COL.hot : COL.muted));
              heads.attr('fill', e => (e.beat === b ? COL.hot : COL.muted));
              ink.each(function (e) { T(d3.select(this), animate, DUR.move, delayOf(e)).attr('stroke-dashoffset', e.beat <= b ? 0 : e.len); });
              heads.each(function (e) { T(d3.select(this), animate, DUR.fade, delayOf(e) + (e.beat === b && animate ? DUR.move * 0.8 : 0)).attr('opacity', e.beat <= b ? 1 : 0); });
              token.interrupt();
              const last = ch.at(-1);
              if (!last) { const n = N.find(x => x.beat === b); token.attr('transform', `translate(${n.x},${n.y + BH / 2})`); return; }
              if (!animate || RM) { token.attr('transform', along(last, 1)); return; }
              token.attr('transform', along(ch[0], 0));
              let tr = token;
              ch.forEach(e => { tr = tr.transition().duration(DUR.move).ease(EASE).attrTween('transform', () => t => along(e, t)); });
            },
          };
        },
        panel(b) {
          const LC = laneCol(), here = N.filter(n => n.beat === b);
          return { title: wf.beats[b][1], html: `<ul class="bo-list">${here.map(n => `<li><span class="bo-badge" style="background:${LC[n.lane]}">${ABBR[n.lane]}</span><span><b>${n.label}</b>${n.next ? ' · next' : ''}<br>${n.sub}</span></li>`).join('')}</ul>` };
        },
        caption(b) {
          const c = counts(b), n = wf.beats.length;
          return [wf.beats[b][2], `step <b>${b + 1}</b> of ${n} · ${plural(c.k[0], 'step')} by them · ${c.k[1]} by Ontos · ${c.k[2]} on the platforms${c.next ? ` · ${c.next} next` : ''}`];
        },
      });
    });
  })();
""" + END + '\n'

deck = deck_dir / 'deck.html'
s = deck.read_text()
if BEGIN in s:
    a, b = s.index(BEGIN), s.index(END) + len(END) + 1
    s = s[:a] + s[b:]
anchor = '  </script>\n  <!-- BO:JS END -->'
assert s.count(anchor) == 1
s = s.replace(anchor, JS + anchor)
deck.write_text(s)

# notes: one BO_NOTES entry per workflow
notes = deck_dir / 'speaker-notes.html'
t = notes.read_text()
NB, NE = '      /* WF:BEGIN */', '      /* WF:END */'
if NB in t:
    a, b = t.index(NB), t.index(NE) + len(NE) + 1
    t = t[:a] + t[b:]
entries = ''.join(f"      'wf-{k}': {{\n        title: {json.dumps(v['title'])},\n        beats: [\n"
                  + ''.join(f"          [{json.dumps(n)}, {json.dumps(x)}],\n" for n, _, x in v['beats'])
                  + "        ],\n      },\n" for k, v in WF.items())
anchor = "    };\n    const CMD_KEY"
assert t.count(anchor) == 1
t = t.replace(anchor, NB + '\n' + entries + NE + '\n' + anchor)
notes.write_text(t)
print('wf written:', ', '.join(WF))
