
  /* Blowout: how one question becomes products, as three swimlanes lit beat by beat. Future steps stay as ghosts. */
  (() => {
    if (!window.bo) return;
    const FL = {
      title: 'A question in business words ends at governed products, not at tables',
      lanes: ['Person or agent', 'Ontos', 'Unity Catalog'],
      nodes: [
        ['p0', 0, 0, 0, 'Asks a question', 'Which customers are likely to leave us?'],
        ['o1', 1, 1, 1, 'Embeds the question', 'A vector of its meaning', true],
        ['o2', 1, 2, 2, 'Finds nearest concepts', 'Churn, Customer and Loyalty member'],
        ['o3', 1, 3, 3, 'Follows semantic links', 'Products, contracts and assets that inherit them'],
        ['u4', 2, 4, 4, 'Checks access', 'Grants and policies for this person'],
        ['o5', 1, 5, 5, 'Ranks and answers', 'With owner, status and contract'],
        ['p5', 0, 5, 5, 'Gets products', 'In the marketplace, or through MCP, for example in Genie One'],
      ],
      edges: [['p0', 'o1'], ['o1', 'o2'], ['o2', 'o3'], ['o3', 'u4'], ['u4', 'o5'], ['o5', 'p5']],
      beats: [
        ['Ask', 'The question uses business words', 'No table names and no schema: a person in the marketplace, or an agent through MCP, asks in plain language.'],
        ['Embed', 'Next: the question becomes a vector', 'In progress: Ontos embeds the question, so similar meanings land close together even when the words differ.'],
        ['Concepts', 'Meaning first, then data', 'The nearest concepts in the ontology are Churn, Customer and Loyalty member, found by concept search today.'],
        ['Links', 'Inheritance does the reach', 'Semantic links lead from those concepts to the products, contracts and assets that carry them, directly or by inheritance.'],
        ['Access', 'Only what this person may see', 'Results respect the asker\'s own permissions, so discovery never leaks what someone cannot access.'],
        ['Answer', 'Products, with their trust signals', 'Ontos ranks the products and answers with owner, status and contract, in the marketplace or straight to the agent.'],
      ],
    };
    const VB = [1000, 500], LANE0 = 92, LY = i => 24 + i * 158, LH = 150, BH = 100, GAP = 28;
    const ncols = d3.max(FL.nodes, n => n[2]) + 1, cw = (VB[0] - LANE0 - 8) / ncols, bw = cw - GAP;
    const N = FL.nodes.map(([id, lane, col, beat, label, sub, next]) => ({ id, lane, col, beat, label, sub, next: !!next, x: LANE0 + cw * col + GAP / 2, y: LY(lane) + (LH - BH) / 2 }));
    const byId = Object.fromEntries(N.map(n => [n.id, n]));
    const laneCol = () => [COL.cat[4], COL.accent, COL.cat[2]];
    const ABBR = ['Q', 'ON', 'UC'];
    const E = FL.edges.map(([a, b]) => {
      const s = byId[a], t = byId[b], beat = Math.max(s.beat, t.beat), scy = s.y + BH / 2, tcy = t.y + BH / 2;
      let pts;
      if (s.col === t.col) pts = s.lane < t.lane ? [[s.x + bw / 2, s.y + BH], [t.x + bw / 2, t.y]] : [[s.x + bw / 2, s.y], [t.x + bw / 2, t.y + BH]];
      else if (s.lane === t.lane) pts = [[s.x + bw, scy], [t.x, tcy]];
      else { const gx = s.x + bw + GAP / 2; pts = [[s.x + bw, scy], [gx, scy], [gx, tcy], [t.x, tcy]]; }
      return { id: `${a}>${b}`, a, b, beat, pts };
    });
    const hits = (p1, p2, n) => { const x0 = Math.min(p1[0], p2[0]), x1 = Math.max(p1[0], p2[0]), y0 = Math.min(p1[1], p2[1]), y1 = Math.max(p1[1], p2[1]);
      return x1 > n.x + 1 && x0 < n.x + bw - 1 && y1 > n.y + 1 && y0 < n.y + BH - 1; };
    claim(E.every(e => N.every(n => n.id === e.a || n.id === e.b || e.pts.slice(1).every((q, i) => !hits(e.pts[i], q, n)))), 'ask: no connector crosses a step box');
    claim(FL.beats.every((_, b) => N.some(n => n.beat === b)), 'ask: every beat lights at least one step');
    const chain = b => { const out = []; for (const e of E.filter(x => x.beat === b)) if (!out.length || out.at(-1).b === e.a) out.push(e); return out; };
    window.bo.define('ask', {
      name: 'How a question becomes products', prov: 'stated', viewBox: VB, beats: FL.beats.map(x => x[0]),
      crumb: 'Discovery · how a question becomes products', title: FL.title,
      lead: 'Three lanes: who asks, what Ontos does with the question, and what Unity Catalog contributes. Dashed steps are in progress.',
      build(svg) {
        const LC = laneCol();
        FL.lanes.forEach((name, i) => {
          svg.append('rect').attr('x', 0).attr('y', LY(i)).attr('width', VB[0]).attr('height', LH).attr('rx', 12).attr('fill', COL.grid).attr('opacity', 0.55);
          svg.append('rect').attr('x', 0).attr('y', LY(i)).attr('width', 5).attr('height', LH).attr('rx', 2).attr('fill', LC[i]);
          fillText(svg.append('text').attr('x', 16).attr('y', LY(i) + LH / 2 - 8).attr('fill', COL.ink), name, { size: 12.5, minSize: 10.5, maxW: LANE0 - 22, maxLines: 3, weight: 700 });
        });
        illusTag(svg, VB[0] - 6, 14, 'Illustrative question');
        const ghosts = svg.append('g').selectAll('path').data(E, e => e.id).join('path').attr('fill', 'none').attr('d', e => d3.line()(e.pts)).attr('stroke', COL.faint).attr('stroke-width', 1.4).attr('stroke-dasharray', '2 4');
        const ink = svg.append('g').selectAll('path').data(E, e => e.id).join('path').attr('fill', 'none').attr('d', e => d3.line()(e.pts)).attr('stroke-width', 2.2);
        ink.each(function (e) { e.len = this.getTotalLength(); }).attr('stroke-dasharray', e => `${e.len} ${e.len}`).attr('stroke-dashoffset', e => e.len);
        const heads = svg.append('g').selectAll('path').data(E, e => e.id).join('path').attr('d', 'M-9,-5 L0,0 L-9,5 z')
          .attr('transform', e => { const [p1, p2] = e.pts.slice(-2); return `translate(${p2}) rotate(${Math.atan2(p2[1] - p1[1], p2[0] - p1[0]) * 180 / Math.PI})`; });
        const nodes = svg.append('g').selectAll('g').data(N, n => n.id).join('g').attr('transform', n => `translate(${n.x},${n.y})`);
        nodes.append('rect').attr('width', bw).attr('height', BH).attr('rx', 10).attr('fill', n => d3.color(LC[n.lane]).copy({ opacity: 0.16 })).attr('stroke', n => LC[n.lane])
          .attr('stroke-width', 1.4).attr('stroke-dasharray', n => (n.next ? '5 4' : null));
        const hl = nodes.append('rect').attr('x', -4).attr('y', -4).attr('width', bw + 8).attr('height', BH + 8).attr('rx', 13).attr('fill', 'none').attr('stroke', COL.hot).attr('stroke-width', 2.4);
        nodes.each(function (n) {
          const g = d3.select(this);
          const lab = fillText(g.append('text').attr('x', 10).attr('y', 21).attr('fill', COL.ink), n.label, { size: 13, minSize: 11, lineH: 1.2, maxW: bw - 20, maxLines: 2, weight: 700 });
          const ll = lab.selectAll('tspan').size(), ls = Number(lab.attr('font-size'));
          fillText(g.append('text').attr('x', 10).attr('y', 21 + (ll - 1) * ls * 1.2 + 18).attr('fill', COL.muted), n.sub, { size: 11, minSize: 9.5, lineH: 1.25, maxW: bw - 20, maxLines: 3 });
          if (n.next) g.append('text').attr('class', 'mono').attr('x', bw).attr('y', -7).attr('text-anchor', 'end').attr('font-size', 10).attr('font-weight', 700).attr('letter-spacing', '.08em').attr('fill', COL.muted).text('IN PROGRESS');
        });
        const token = svg.append('circle').attr('r', 6.5).attr('fill', COL.hot).attr('stroke', COL.stage).attr('stroke-width', 2.5);
        const along = (e, t) => { const q = ink.filter(x => x === e).node().getPointAtLength(t * e.len); return `translate(${q.x},${q.y})`; };
        return {
          paint(b, animate) {
            const ch = chain(b), order = new Map(ch.map((e, i) => [e, i])), delayOf = e => (animate && order.has(e) ? order.get(e) * DUR.move : 0);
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
        return { title: FL.beats[b][1], html: `<ul class="bo-list">${here.map(n => `<li><span class="bo-badge" style="background:${LC[n.lane]}">${ABBR[n.lane]}</span><span><b>${n.label}</b>${n.next ? ' · in progress' : ''}<br>${n.sub}</span></li>`).join('')}</ul>` };
      },
      caption(b) {
        const lit = N.filter(n => n.beat <= b);
        return [FL.beats[b][2], `beat <b>${b + 1}</b> of ${FL.beats.length} · ${lit.filter(n => n.lane === 1).length} steps in Ontos · ${lit.filter(n => n.next).length} in progress`];
      },
    });
  })();
