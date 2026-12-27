  <script>
  /* ───────── 04 · builder-mapper: schemas → builder → drafted terms → mapper → linked entities ───────── */
  registerViz('builder-mapper', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-builder-mapper'), W, H);
    arrowMarker(svg, 'bm-a', COL.muted);
    header(svg, 24, 22, 'Unity Catalog schemas'); header(svg, 500, 22, 'Drafted ontology'); header(svg, 960, 22, 'Ontos entities');
    const RH = 21, cardY = [36, 162, 288];
    const cards = svg.append('g').selectAll('g').data(BM.tables).join('g').attr('transform', (_, i) => `translate(24,${cardY[i]})`);
    cards.append('rect').attr('width', 236).attr('height', t => 30 + t[1].length * RH).attr('rx', 10).attr('fill', COL.grid).attr('stroke', COL.cat[0]);
    cards.append('text').attr('class', 'mono').attr('x', 12).attr('y', 20).attr('font-size', 12.5).attr('font-weight', 700).attr('fill', COL.ink).text(t => t[0]);
    cards.each(function (t) { t[1].forEach((c, j) => d3.select(this).append('text').attr('class', 'mono').attr('x', 22).attr('y', 44 + j * RH).attr('font-size', 11.5).attr('fill', COL.muted).text(c)); });
    const station = (x, title, sub) => {
      const g = svg.append('g').attr('transform', `translate(${x},160)`);
      g.append('rect').attr('width', 160).attr('height', 110).attr('rx', 12).attr('fill', d3.color(COL.accent).copy({ opacity: 0.18 })).attr('stroke', COL.accent);
      g.append('text').attr('x', 14).attr('y', 28).attr('font-size', 14).attr('font-weight', 700).attr('fill', COL.ink).text(title);
      fillText(g.append('text').attr('x', 14).attr('y', 52).attr('fill', COL.muted), sub, { size: 11.5, minSize: 10, maxW: 134, maxLines: 3 });
      return g;
    };
    const builder = station(300, 'Ontology builder', 'An LLM agent reads the schemas and drafts concepts and properties');
    const mapper = station(780, 'Ontology mapper', 'Scores names, types and context to suggest links');
    const wires = svg.append('g').attr('fill', 'none').attr('stroke', COL.muted).attr('stroke-width', 1.5);
    BM.tables.forEach((t, i) => wires.append('path').attr('class', 'w0').attr('d', elbow(260, cardY[i] + 15, 296, 215, 280)).attr('marker-end', 'url(#bm-a)'));
    const w1 = wires.append('path').attr('d', elbow(460, 215, 496, 215)).attr('marker-end', 'url(#bm-a)');
    const w2 = wires.append('path').attr('d', elbow(744, 215, 776, 215)).attr('marker-end', 'url(#bm-a)');
    const EY = i => 40 + i * 98;
    const w3 = BM.maps.map((_, i) => wires.append('path').attr('d', elbow(940, 215, 956, EY(i) + 35, 948)).attr('marker-end', 'url(#bm-a)'));
    // Drafted terms, one row each.
    const rows = svg.append('g').selectAll('g').data(BM.terms).join('g').attr('transform', (_, i) => `translate(500,${40 + i * 46})`);
    const rowBox = rows.append('rect').attr('width', 244).attr('height', 38).attr('rx', 8).attr('fill', COL.grid).attr('stroke-width', 1.4);
    const rowName = rows.append('text').attr('x', 12).attr('y', 17).attr('font-size', 12.5).attr('font-weight', 600).attr('fill', COL.ink);
    const rowSub = rows.append('text').attr('class', 'mono').attr('x', 12).attr('y', 31).attr('font-size', 10.5).attr('fill', COL.muted);
    const ents = svg.append('g').selectAll('g').data(BM.maps).join('g').attr('transform', (_, i) => `translate(960,${EY(i)})`);
    const entBox = ents.append('rect').attr('width', 220).attr('height', 70).attr('rx', 10).attr('fill', COL.grid).attr('stroke-width', 1.4);
    ents.append('text').attr('class', m => (m[1] === 'column' ? 'mono' : null)).attr('x', 12).attr('y', 22).attr('font-size', 12.5).attr('font-weight', 600).attr('fill', COL.ink).text(m => m[0]);
    ents.append('text').attr('x', 12).attr('y', 38).attr('font-size', 10.5).attr('fill', COL.muted).text(m => m[1]);
    const sugg = ents.append('text').attr('x', 12).attr('y', 58).attr('font-size', 11.5).attr('font-weight', 600);
    const kept = BM.terms.filter(t => !t[3]).length, changed = BM.terms.filter(t => t[3]).length;
    const sc = BM.maps.map(m => m[4]);
    const CAP = [
      ['Start from what exists: the builder reads table and column metadata from Unity Catalog, not the data itself.', `<b>${BM.tables.length}</b> tables · ${d3.sum(BM.tables, t => t[1].length)} columns`],
      ['It drafts concepts and properties, with where each came from. Everything drafted is marked Suggested until reviewed.', `<b>${BM.terms.length}</b> terms drafted · ${BM.terms.filter(t => t[1] === 'c').length} concepts · ${BM.terms.filter(t => t[1] === 'p').length} properties`],
      ['A steward reviews the draft: most terms are kept, and Loyalty tier is changed from a concept to a property.', `<b>${kept}</b> kept · ${changed} changed`],
      ['The mapper suggests where each term applies, on products, contracts and columns, with a match score.', `<b>${BM.maps.length}</b> suggestions · scores ${d3.min(sc)}–${d3.max(sc)}`],
      ['Accepted suggestions become semantic links, and inheritance carries them further down each product tree.', `<b>${BM.maps.length}</b> semantic links accepted`],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state, dim = 0.14;
      setButtons(s);
      T(cards, animate, DUR.fade).attr('opacity', 1);
      T(wires.selectAll('.w0'), animate, DUR.fade).attr('opacity', s >= 1 ? 1 : dim);
      T(builder, animate, DUR.fade).attr('opacity', s >= 1 ? 1 : dim);
      T(w1, animate, DUR.fade).attr('opacity', s >= 1 ? 1 : dim);
      T(rows, animate, DUR.fade).attr('opacity', s >= 1 ? 1 : dim);
      rowBox.attr('stroke', t => (t[1] === 'c' && !(s >= 2 && t[3]) ? COL.cat[3] : COL.cat[2])).attr('stroke-dasharray', s === 1 ? '5 4' : null);
      rowName.text(t => `${(t[1] === 'c' && !(s >= 2 && t[3])) ? '◆' : '●'} ${s >= 2 && t[3] ? t[0].toLowerCase() : t[0]}`);
      rowSub.text(t => (s >= 2 && t[3] ? t[3] : `from ${t[2]}`)).attr('fill', t => (s >= 2 && t[3] ? COL.hot : COL.muted));
      T(mapper, animate, DUR.fade).attr('opacity', s >= 3 ? 1 : dim);
      T(w2, animate, DUR.fade).attr('opacity', s >= 3 ? 1 : dim);
      w3.forEach(w => T(w, animate, DUR.fade).attr('opacity', s >= 3 ? 1 : dim));
      T(ents, animate, DUR.fade).attr('opacity', s >= 3 ? 1 : 0.35);
      entBox.attr('stroke', s >= 4 ? COL.ok : s === 3 ? COL.muted : COL.faint).attr('stroke-dasharray', s === 3 ? '5 4' : null);
      sugg.text(m => (s < 3 ? '' : `${m[2] === 'c' ? '◆' : '●'} ${m[3]} · ${s >= 4 ? 'linked ✓' : `suggested ${m[4]}`}`)).attr('fill', s >= 4 ? COL.ok : COL.muted);
      setCap(slide, 'builder-mapper', CAP[s]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });

  /* ───────── 05 · domain-slice: questions × terms, sources beneath, coverage at the end ───────── */
  registerViz('domain-slice', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-domain-slice'), W, H);
    const X0 = 470, CW = 82, RY = i => 96 + i * 52, cx = j => X0 + j * CW + CW / 2;
    header(svg, 24, 30, 'Questions users ask');
    const heads = svg.append('g').selectAll('text').data(DS.T).join('text').attr('fill', COL.ink);
    heads.each(function (t, j) { d3.select(this).attr('x', cx(j)).attr('y', 30).attr('text-anchor', 'middle'); fillText(d3.select(this), t[0], { size: 12, minSize: 10.5, maxW: CW - 8, maxLines: 2, weight: 700 }); });
    svg.append('g').selectAll('line').data(DS.T).join('line').attr('x1', (_, j) => X0 + j * CW).attr('x2', (_, j) => X0 + j * CW).attr('y1', 66).attr('y2', 318).attr('stroke', COL.faint);
    const rows = svg.append('g').selectAll('g').data(DS.Q).join('g').attr('transform', (_, i) => `translate(0,${RY(i)})`);
    rows.append('rect').attr('x', 16).attr('y', -20).attr('width', 1168).attr('height', 40).attr('rx', 8).attr('fill', COL.grid);
    rows.append('text').attr('x', 30).attr('y', 5).attr('font-size', 13.5).attr('fill', COL.ink).text(q => q[0]);
    const cells = rows.selectAll('circle').data(q => q[1].map(t => DS.T.findIndex(x => x[0] === t))).join('circle').attr('cx', j => cx(j)).attr('cy', 0).attr('r', 9);
    const verdict = rows.append('text').attr('x', 1160).attr('y', 6).attr('text-anchor', 'middle').attr('font-size', 17).attr('font-weight', 700);
    header(svg, 24, 352, 'Source behind each term');
    const src = svg.append('g').selectAll('g').data(DS.T).join('g').attr('transform', (_, j) => `translate(${X0 + j * CW + 4},334)`);
    src.append('rect').attr('width', CW - 8).attr('height', 50).attr('rx', 8).attr('stroke-width', 1.4);
    src.append('text').attr('class', 'mono').attr('x', (CW - 8) / 2).attr('y', 21).attr('text-anchor', 'middle').attr('font-size', 11).attr('fill', COL.ink).text(t => t[1] || 'none');
    src.append('text').attr('class', 'mono').attr('x', (CW - 8) / 2).attr('y', 38).attr('text-anchor', 'middle').attr('font-size', 10).attr('fill', COL.muted).text(t => t[2] || 'no source');
    claim(DS.T.every(t => textW(t[2] || 'no source', 10, { mono: true }) <= CW - 16 && textW(t[1] || 'none', 11, { mono: true }) <= CW - 16), 'domain-slice: every source label fits its column');
    const gapCols = DS.T.map((t, j) => (t[1] ? null : j)).filter(j => j != null);
    const CAP = [
      ['Begin with the questions a group of users actually asks of its data, in their own words.', `<b>${DS.Q.length}</b> questions · one marketing team`],
      ['Each question uses a few business terms. Together they are the slice: just enough ontology, not the enterprise.', `<b>${DS.T.length}</b> terms · ${DS.uses} uses across the questions`],
      ['Each term is mapped to the source that carries it. One term, Consent, has no source yet.', `<b>${DS.T.length - DS.gaps.length}</b> of ${DS.T.length} terms have a source · gap: ${DS.gaps.join(', ')}`],
      [`${cap(word(DS.covered))} of ${word(DS.Q.length)} questions can now be answered by meaning; the consent gap is the next thing to close.`, `coverage <b>${DS.covered}</b> of ${DS.Q.length} questions`],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state;
      setButtons(s);
      T(cells, animate, DUR.fade).attr('opacity', s >= 1 ? 1 : 0)
        .attr('fill', j => (s >= 3 && gapCols.includes(j) ? COL.bad : COL.cat[3]));
      T(src, animate, DUR.fade).attr('opacity', s >= 2 ? 1 : 0.12);
      src.select('rect').attr('fill', t => (t[1] ? d3.color(COL.cat[0]).copy({ opacity: 0.14 }) : 'none')).attr('stroke', t => (t[1] ? COL.cat[0] : COL.bad))
        .attr('stroke-dasharray', t => (t[1] ? null : '4 3'));
      verdict.text((_, i) => (DS.ok[i] ? '✓' : '✗')).attr('fill', (_, i) => (DS.ok[i] ? COL.ok : COL.bad));
      T(verdict, animate, DUR.fade).attr('opacity', s >= 3 ? 1 : 0);
      setCap(slide, 'domain-slice', CAP[s]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });

  /* ───────── 06 · overlay: three bands; alignment edges appear band by band ───────── */
  registerViz('overlay', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-overlay'), W, H);
    arrowMarker(svg, 'ov-a', COL.muted);
    const BY = [[24, 110], [158, 112], [306, 112]], BC = [COL.cat[4], COL.cat[0], COL.cat[3]];
    const bands = svg.append('g').selectAll('g').data(OV.BANDS).join('g');
    bands.append('rect').attr('x', 10).attr('y', (_, i) => BY[i][0]).attr('width', W - 20).attr('height', (_, i) => BY[i][1]).attr('rx', 12).attr('fill', COL.grid);
    bands.append('text').attr('x', 24).attr('y', (_, i) => BY[i][0] + 20).attr('font-size', 11.5).attr('font-weight', 700).attr('letter-spacing', '.12em')
      .attr('fill', (_, i) => BC[i]).text(b => `${b[0]} · ${b[1]}`.toUpperCase());
    const tag = svg.append('text').attr('class', 'mono').attr('x', W - 24).attr('y', BY[1][0] + 20).attr('text-anchor', 'end').attr('font-size', 11).attr('fill', COL.muted)
      .text('loaded as-is from a Turtle file');
    const by = {}, gE = svg.append('g'), gN = svg.append('g');
    OV.N.forEach(n => { by[n.id] = { ...n, ...pill(gN, n.x, n.y, n.label, { color: BC[n.band], mono: n.band < 2, size: n.band < 2 ? 12 : 13 }) }; });
    const inh = svg.append('text').attr('class', 'mono').attr('x', by.person.x + 12).attr('y', by.person.y + 36).attr('text-anchor', 'start').attr('font-size', 11)
      .attr('fill', COL.muted).text(`brings ${OV.inherited.join(' · ')}`);
    const edges = OV.E.map(e => {
      const A = by[e.a], B = by[e.b], [p1, p2] = seg([A.x, A.y], A, [B.x, B.y], B), g = gE.append('g');
      g.append('line').attr('x1', p1[0]).attr('y1', p1[1]).attr('x2', p2[0]).attr('y2', p2[1]).attr('stroke', e.from === 2 ? COL.hot : COL.muted).attr('stroke-width', 1.8)
        .attr('marker-end', 'url(#ov-a)').attr('stroke-dasharray', e.label === 'exactMatch' ? '5 4' : null);
      const vert = Math.abs(p1[0] - p2[0]) < 4;
      g.append('text').attr('class', 'mono').attr('x', (p1[0] + p2[0]) / 2 + (vert ? 10 : 0)).attr('y', (p1[1] + p2[1]) / 2 + (vert ? 4 : -8))
        .attr('text-anchor', vert ? 'start' : 'middle').attr('font-size', 11).attr('fill', e.from === 2 ? COL.hot : COL.muted).text(e.label).call(halo);
      return { ...e, g };
    });
    const align = OV.E.filter(e => e.from === 2).length, upper = OV.E.filter(e => e.from === 3).length;
    const CAP = [
      ['Your domain slice has its own terms, in your own language. On its own it is an island.', `<b>${OV.N.filter(n => n.band === 2).length}</b> domain terms · 1 internal link`],
      [`Load an existing ontology as-is from Turtle or RDF/XML. Ontos ships a library of ${LIB.ontologies} across ${LIB.verticals} verticals.`, `library: <b>${LIB.ontologies}</b> ontologies · ${list(LIB.examples)}`],
      ['Relate your terms to it: an order is exactly a schema.org Order, a customer is a role a Person plays, and inherits name and email.', `<b>${align}</b> alignments · ${OV.inherited.length} properties inherited`],
      ['An upper ontology sits above both, so very different domains still meet at shared, abstract classes.', `<b>${upper}</b> upper links · ${OV.N.length} classes in three layers`],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state, vis = band => (band === 2 ? 0 : band === 1 ? 1 : 3);
      setButtons(s);
      T(bands, animate, DUR.fade).attr('opacity', (_, i) => (vis(i) <= s ? 1 : 0.3));
      Object.values(by).forEach(n => T(n.g, animate, DUR.fade).attr('opacity', vis(n.band) <= s ? 1 : 0.1));
      edges.forEach(e => T(e.g, animate, DUR.fade).attr('opacity', e.from <= s ? 1 : 0));
      T(tag, animate, DUR.fade).attr('opacity', s >= 1 ? 1 : 0);
      T(inh, animate, DUR.fade).attr('opacity', s >= 2 ? 1 : 0);
      setCap(slide, 'overlay', CAP[s]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });

  /* ───────── 07 · discovery: eight persistent rows re-rank under four matchers ───────── */
  registerViz('discovery', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-discovery'), W, H);
    const BX = 400, BW = 640, RY = r => 98 + r * 40;
    const q = svg.append('g').attr('transform', 'translate(16,14)');
    q.append('rect').attr('width', W - 32).attr('height', 44).attr('rx', 22).attr('fill', COL.grid).attr('stroke', COL.faint);
    q.append('text').attr('x', 22).attr('y', 28).attr('font-size', 15).attr('font-weight', 600).attr('fill', COL.ink).text(`“${DI.question}”`);
    const how = q.append('text').attr('class', 'mono').attr('x', W - 54).attr('y', 27).attr('text-anchor', 'end').attr('font-size', 11.5).attr('fill', COL.muted);
    const rows = svg.append('g').selectAll('g').data(DI.P, p => p.id).join('g');
    const rank = rows.append('text').attr('x', 30).attr('y', 5).attr('font-size', 13).attr('font-weight', 700).attr('fill', COL.muted);
    rows.append('text').attr('x', 56).attr('y', 5).attr('font-size', 13.5).attr('fill', COL.ink).text(p => p.name);
    rows.append('text').attr('x', 56 + 0).attr('y', 5).attr('dx', p => textW(p.name, 13.5) + 10).attr('font-size', 11).attr('fill', COL.muted).text(p => p.domain);
    rows.append('rect').attr('x', BX).attr('y', -10).attr('width', BW).attr('height', 18).attr('rx', 4).attr('fill', COL.grid);
    const bars = rows.append('rect').attr('x', BX).attr('y', -10).attr('height', 18).attr('rx', 4);
    const val = rows.append('text').attr('class', 'mono').attr('y', 4).attr('font-size', 11.5);
    claim(DI.P.every(p => 56 + textW(p.name, 13.5) + 10 + textW(p.domain, 11) < BX - 10), 'discovery: every product name fits before the bars');
    const top = k => DI.rank(k)[0];
    const CAP = [
      ['Keyword search needs the same words: it finds HR leave management and regional customer counts, and misses churn.', k => `top hit <b>${top(k).name}</b> · ${DI.P.filter(p => p.s[k] > 0).length} of ${DI.P.length} match`],
      ['Fuzzy search forgives spelling, so customer matches customers. It still cannot tell leaving a company from taking leave.', k => `top hits tie at <b>${top(k).s[k]}</b> · ${DI.P.filter(p => p.s[k] > 0).length} of ${DI.P.length} match`],
      ['Concept matching maps the question to Churn and Customer in the ontology, then follows the semantic links to products.', k => `top hit <b>${top(k).name}</b> · HR leave drops to ${DI.rank(k).findIndex(p => p.id === 'leave') + 1} of ${DI.P.length}`],
      ['Vector similarity compares embeddings of the question and the products, ranking even unlinked products by closeness.', k => `top hit <b>${top(k).name}</b> · every product scored · in progress`],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const k = state, order = DI.rank(k), r = Object.fromEntries(order.map((p, i) => [p.id, i]));
      setButtons(k);
      how.text(DI.how[k]);
      T(rows, animate).attr('transform', p => `translate(0,${RY(r[p.id])})`).attr('opacity', p => (p.s[k] > 0 ? 1 : 0.38));
      rank.text(p => r[p.id] + 1);
      T(bars, animate).attr('width', p => Math.max(0, p.s[k] * BW)).attr('fill', p => (r[p.id] < 3 && p.s[k] > 0 ? COL.hot : COL.cat[0]));
      T(val, animate).attr('x', p => BX + p.s[k] * BW + 10);
      val.text(p => (p.s[k] > 0 ? p.s[k].toFixed(2) : 'no match')).attr('fill', p => (p.s[k] > 0 ? COL.ink : COL.muted));
      const [what, num] = CAP[k];
      setCap(slide, 'discovery', [what, num(k)]);
    }
    const launch = slide.querySelector('[data-bo-launch]');
    if (window.bo?.has(launch.dataset.boLaunch)) {
      launch.hidden = false;
      launch.addEventListener('click', ev => { ev.stopPropagation(); window.bo.open(launch.dataset.boLaunch, { returnFocus: launch }); });
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });

  /* ───────── 08 · iceberg: the tip above the waterline, governance layers revealed beneath ───────── */
  registerViz('iceberg', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-iceberg'), W, H), WL = 92;
    svg.append('rect').attr('x', 0).attr('y', WL).attr('width', W).attr('height', H - WL).attr('fill', d3.color(COL.accent).copy({ opacity: 0.1 }));
    svg.append('line').attr('x1', 0).attr('x2', W).attr('y1', WL).attr('y2', WL).attr('stroke', COL.accent).attr('stroke-width', 1.5);
    svg.append('text').attr('x', 20).attr('y', WL - 10).attr('font-size', 11).attr('font-weight', 700).attr('letter-spacing', '.12em').attr('fill', COL.muted).text('WHAT PEOPLE SEE FIRST');
    svg.append('text').attr('x', 20).attr('y', WL + 22).attr('font-size', 11).attr('font-weight', 700).attr('letter-spacing', '.12em').attr('fill', COL.muted).text('WHAT IT CAN DRIVE');
    const tip = svg.append('path').attr('d', 'M500,92 L548,44 L590,24 L634,40 L700,92 Z').attr('fill', COL.ink).attr('opacity', 0.92);
    const tipT = svg.append('g').attr('transform', 'translate(730,40)');
    tipT.append('text').attr('font-size', 16).attr('font-weight', 700).attr('fill', COL.ink).text(IB.tip[0]);
    tipT.append('text').attr('y', 20).attr('font-size', 12).attr('fill', COL.muted).text(IB.tip[1]);
    statusChip(tipT, textW(IB.tip[0], 16, { weight: 700 }) + 12, -5, IB.tip[2]);
    const body = 'M380,92 L820,92 L980,190 L1010,300 L900,412 L300,412 L200,300 L260,180 Z';
    svg.append('defs').append('clipPath').attr('id', 'ib-clip').append('path').attr('d', body);
    svg.append('path').attr('d', body).attr('fill', d3.color(COL.ink).copy({ opacity: 0.08 })).attr('stroke', COL.faint);
    const LY = i => 100 + i * 44.6;
    const layers = svg.append('g').attr('clip-path', 'url(#ib-clip)').selectAll('g').data(IB.layers).join('g').attr('transform', (_, i) => `translate(0,${LY(i)})`);
    const lrect = layers.append('rect').attr('x', 180).attr('width', 840).attr('height', 42).attr('fill', COL.ink);
    const ltext = svg.append('g').selectAll('g').data(IB.layers).join('g').attr('transform', (_, i) => `translate(420,${LY(i) + 18})`);
    ltext.append('text').attr('font-size', 14).attr('font-weight', 700).attr('fill', COL.ink).text(l => l[0]);
    ltext.append('text').attr('y', 17).attr('font-size', 11.5).attr('fill', COL.muted).text(l => l[1]);
    ltext.each(function (l) { statusChip(d3.select(this), 420, 2, l[2], { anchor: 'end' }); });
    claim(IB.layers.every(l => textW(l[0], 14, { weight: 700 }) < 420 - 100), 'iceberg: every layer label fits beside its status');
    const lit = s => IB.groups.slice(0, s + 1).flat();
    const CAP = [
      ['Discovery is what most teams start with, and it pays off fast. It is also only what shows above the water.', `discovery: concepts <b>today</b> · vectors in progress`],
      ['Below it, the same properties carry data quality rules and check whether joins in a pipeline make sense.', s => counts(s)],
      ['Further down, conditions trigger actions, policies govern access, and authority relations bound what agents may decide.', s => counts(s)],
      ['At the base, offerings described by meaning travel between marketplaces, and agents reach all of it through MCP.', s => counts(s)],
    ];
    const counts = s => { const L = lit(s).map(i => IB.layers[i]); return `<b>${L.length}</b> of ${IB.layers.length} layers · ${['today', 'progress', 'exploring'].map(k => `${L.filter(l => l[2] === k).length} ${STATUS[k].toLowerCase()}`).join(' · ')}`; };
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state, on = new Set(lit(s)), now = new Set(IB.groups[s]);
      setButtons(s);
      T(tip, animate, DUR.fade).attr('opacity', s === 0 ? 1 : 0.6);
      T(lrect, animate, DUR.fade).attr('opacity', (_, i) => (now.has(i) ? 0.16 : on.has(i) ? 0.08 : 0));
      T(ltext, animate, DUR.fade).attr('opacity', (_, i) => (on.has(i) ? 1 : 0.12));
      const [what, num] = CAP[s];
      setCap(slide, 'iceberg', [what, typeof num === 'function' ? num(s) : num]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });
  </script>

  <script>
  /* ───────── 09 · rules: a SHACL shape on a property becomes rules on the columns that carry it ───────── */
  registerViz('rules', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-rules'), W, H);
    arrowMarker(svg, 'ru-a', COL.muted);
    const code = svg.append('g').attr('transform', 'translate(20,40)');
    code.append('rect').attr('width', 470).attr('height', 220).attr('rx', 12).attr('fill', COL.grid).attr('stroke', COL.faint);
    code.append('text').attr('class', 'mono').attr('x', 16).attr('y', 26).attr('font-size', 11).attr('fill', COL.muted).text('customer-id.shacl.ttl');
    const lines = code.selectAll('text.ln').data(RU.shape).join('text').attr('class', 'mono ln').attr('x', 16).attr('xml:space', 'preserve').style('white-space', 'pre').attr('y', (_, i) => 62 + i * 25).attr('font-size', 12.5).attr('fill', COL.ink).text(String);
    claim(RU.shape.every(l => textW(l, 12.5, { mono: true }) < 440), 'rules: every shape line fits the panel');
    const note = svg.append('g').attr('transform', 'translate(20,300)');
    note.append('text').attr('font-size', 12.5).attr('fill', COL.ink).text('W3C SHACL: shapes that valid data must fit');
    note.append('text').attr('y', 22).attr('font-size', 12).attr('fill', COL.muted).text('Shapes export ships with access policies; property-driven rules are exploring');
    statusChip(note, 0, 54, 'exploring');
    const prop = pill(svg, 600, 150, 'customer id', { color: COL.cat[2], mono: true, size: 13 });
    const attach = svg.append('path').attr('d', elbow(490, 150, 600 - prop.hw - 6, 150)).attr('stroke', COL.muted).attr('stroke-width', 1.6).attr('marker-end', 'url(#ru-a)').attr('fill', 'none');
    const CY = i => 26 + i * 100;
    const wires = svg.append('g').selectAll('path').data(RU.cols.filter(c => c[1])).join('path').attr('fill', 'none').attr('stroke', COL.cat[2]).attr('stroke-width', 1.6)
      .attr('marker-end', 'url(#ru-a)').attr('d', (_, i) => elbow(600 + prop.hw + 4, 150, 756, CY(i) + 36, 712));
    const cards = svg.append('g').selectAll('g').data(RU.cols).join('g').attr('transform', (_, i) => `translate(760,${CY(i)})`);
    const cbox = cards.append('rect').attr('width', 420).attr('height', 84).attr('rx', 10).attr('fill', COL.grid).attr('stroke-width', 1.4);
    cards.append('text').attr('class', 'mono').attr('x', 14).attr('y', 22).attr('font-size', 12.5).attr('fill', COL.ink).text(c => c[0]);
    const ptag = cards.append('text').attr('x', 406).attr('y', 22).attr('text-anchor', 'end').attr('font-size', 11).attr('font-weight', 600);
    const rchips = cards.append('g').attr('transform', 'translate(14,34)');
    rchips.each(function (c) {
      if (!c[1]) return;
      let x = 0;
      RU.rules.forEach(r => { const w = textW(r, 11, { mono: true }) + 16; const g = d3.select(this).append('g').attr('transform', `translate(${x},0)`);
        g.append('rect').attr('width', w).attr('height', 20).attr('rx', 5).attr('fill', d3.color(COL.cat[2]).copy({ opacity: 0.16 })).attr('stroke', COL.cat[2]);
        g.append('text').attr('class', 'mono').attr('x', 8).attr('y', 14).attr('font-size', 11).attr('fill', COL.ink).text(r); x += w + 6; });
    });
    const res = cards.append('text').attr('class', 'mono').attr('x', 14).attr('y', 72).attr('font-size', 11.5);
    const fmt = d3.format(','), pct = c => `${((c[2] / c[3]) * 100).toFixed(2)}%`;
    const on = RU.cols.filter(c => c[1]), failing = d3.sum(on, c => c[2]), total = d3.sum(on, c => c[3]);
    const CAP = [
      ['A SHACL shape says what a valid customer id is: present, a string of at least eight digits. It is attached to the property.', `<b>1</b> shape · ${RU.rules.length} constraints`],
      [`The property is assigned to ${word(on.length)} columns in three tables. The fourth column never got the property.`, `<b>${on.length}</b> of ${RU.cols.length} columns carry customer id`],
      ['Each assignment can create the matching data quality rules on the column, with nobody rewriting them per table.', `<b>${on.length * RU.rules.length}</b> rules generated · 0 written by hand`],
      ['Run them like any other check: failures point to the exact columns, and new columns inherit the rules on assignment.', `<b>${fmt(failing)}</b> failing of ${fmt(total)} rows · ${((failing / total) * 100).toFixed(3)}%`],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state;
      setButtons(s);
      T(lines, animate, DUR.fade).attr('opacity', s === 0 ? 1 : 0.55);
      T(attach, animate, DUR.fade).attr('opacity', 1);
      T(wires, animate, DUR.fade).attr('opacity', s >= 1 ? 1 : 0);
      cbox.attr('stroke', c => (s >= 1 && c[1] ? COL.cat[2] : COL.faint));
      ptag.text(c => (s < 1 ? '' : c[1] ? '● customer id' : 'no property, no rule')).attr('fill', c => (c[1] ? COL.cat[2] : COL.muted));
      T(rchips, animate, DUR.fade).attr('opacity', s >= 2 ? 1 : 0);
      res.text(c => (!c[1] ? '' : c[2] === 0 ? `0 failing of ${fmt(c[3])} rows` : `${fmt(c[2])} failing of ${fmt(c[3])} rows · ${pct(c)}`))
        .attr('fill', c => (c[2] ? COL.bad : COL.ok));
      T(res, animate, DUR.fade).attr('opacity', s >= 3 ? 1 : 0);
      setCap(slide, 'rules', CAP[s]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });

  /* ───────── 10 · actions-authority: a threshold triggers an action; an agent request meets an authority relation ───────── */
  registerViz('actions-authority', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-actions-authority'), W, H);
    arrowMarker(svg, 'aa-a', COL.muted);
    svg.append('rect').attr('x', 10).attr('y', 10).attr('width', W - 20).attr('height', 196).attr('rx', 12).attr('fill', COL.grid);
    svg.append('rect').attr('x', 10).attr('y', 218).attr('width', W - 20).attr('height', 202).attr('rx', 12).attr('fill', COL.grid);
    const lane = (y, t, k) => { const g = svg.append('g').attr('transform', `translate(24,${y})`); header(g, 0, 0, t); statusChip(g, textW(t.toUpperCase(), 11.5, { weight: 700 }) + 30, -4, k); };
    lane(34, 'Actions', 'exploring'); lane(242, 'Authority for agents', 'progress');
    const card = (x, y, w, h, title, sub, color) => {
      const g = svg.append('g').attr('transform', `translate(${x},${y})`);
      g.append('rect').attr('width', w).attr('height', h).attr('rx', 10).attr('fill', d3.color(color).copy({ opacity: 0.16 })).attr('stroke', color).attr('stroke-width', 1.4);
      g.append('text').attr('x', 12).attr('y', 22).attr('font-size', 13).attr('font-weight', 700).attr('fill', COL.ink).text(title);
      fillText(g.append('text').attr('x', 12).attr('y', 42).attr('fill', COL.muted), sub, { size: 11.5, minSize: 10, maxW: w - 24, maxLines: 3 });
      return g;
    };
    // Gauge: one value dot slides along the track and crosses the threshold.
    const gx = d3.scaleLinear([0, 1], [40, 320]), gy = 128;
    const gauge = svg.append('g');
    gauge.append('text').attr('x', 40).attr('y', 80).attr('font-size', 12.5).attr('font-weight', 600).attr('fill', COL.ink).text(AA.metric);
    gauge.append('line').attr('x1', gx(0)).attr('x2', gx(1)).attr('y1', gy).attr('y2', gy).attr('stroke', COL.faint).attr('stroke-width', 6).attr('stroke-linecap', 'round');
    gauge.append('line').attr('x1', gx(AA.threshold)).attr('x2', gx(1)).attr('y1', gy).attr('y2', gy).attr('stroke', COL.bad).attr('stroke-width', 6).attr('opacity', 0.5);
    gauge.append('line').attr('x1', gx(AA.threshold)).attr('x2', gx(AA.threshold)).attr('y1', gy - 14).attr('y2', gy + 14).attr('stroke', COL.bad).attr('stroke-width', 2);
    gauge.append('text').attr('class', 'mono').attr('x', gx(AA.threshold)).attr('y', gy + 30).attr('text-anchor', 'middle').attr('font-size', 11).attr('fill', COL.bad).text(`threshold ${AA.threshold}`);
    const dot = gauge.append('circle').attr('cy', gy).attr('r', 9).attr('stroke', COL.stage).attr('stroke-width', 2.5);
    const dotV = gauge.append('text').attr('class', 'mono').attr('y', gy - 16).attr('text-anchor', 'middle').attr('font-size', 12).attr('font-weight', 700);
    const cond = card(370, 64, 220, 104, 'Condition', `churn risk > ${AA.threshold} for any Customer segment`, COL.cat[3]);
    const act = card(640, 64, 220, 104, 'Action · retention review', 'Declared in the graph, linked to Customer 360 and to Churn', COL.cat[0]);
    const effs = AA.effects.map((e, i) => card(910, 52 + i * 66, 270, 54, e, '', COL.cat[1]));
    const wA = svg.append('g').attr('fill', 'none').attr('stroke', COL.muted).attr('stroke-width', 1.6);
    wA.append('path').attr('d', elbow(330, gy, 366, gy)).attr('marker-end', 'url(#aa-a)');
    const wA1 = wA.append('path').attr('d', elbow(590, 116, 636, 116)).attr('marker-end', 'url(#aa-a)');
    const wA2 = AA.effects.map((_, i) => wA.append('path').attr('d', elbow(860, 116, 906, 79 + i * 66, 884)).attr('marker-end', 'url(#aa-a)'));
    const agent = card(40, 274, 290, 104, 'Retention agent', `Proposes a ${AA.ask}% discount for ${AA.customers} Gold customers`, COL.cat[4]);
    const ar = svg.append('g').attr('transform', 'translate(380,258)');
    ar.append('rect').attr('width', 340).attr('height', 146).attr('rx', 10).attr('fill', d3.color(COL.accent).copy({ opacity: 0.16 })).attr('stroke', COL.accent).attr('stroke-width', 1.4);
    ar.append('text').attr('x', 12).attr('y', 22).attr('font-size', 13).attr('font-weight', 700).attr('fill', COL.ink).text('Authority relation · retention offers');
    [['owner', AA.owner], ['decides', `offers up to ${AA.limit}%`], ['DNA coefficient', `${AA.dna} (max ${AA.dnaMax}) ✓`], ['affirmed', `${AA.affirmed[0]} of ${AA.affirmed[1]} roles ✓`]]
      .forEach(([k, v], i) => { ar.append('text').attr('class', 'mono').attr('x', 12).attr('y', 50 + i * 23).attr('font-size', 11.5).attr('fill', COL.muted).text(k);
        ar.append('text').attr('class', 'mono').attr('x', 328).attr('y', 50 + i * 23).attr('text-anchor', 'end').attr('font-size', 11.5).attr('fill', COL.ink).text(v); });
    const dec = card(770, 274, 410, 104, 'Decision', `Allowed up to ${AA.limit}%. The remaining ${AA.ask - AA.limit} points are escalated to ${AA.owner} for approval.`, COL.ok);
    const wB = svg.append('g').attr('fill', 'none').attr('stroke', COL.muted).attr('stroke-width', 1.6);
    const wB1 = wB.append('path').attr('d', elbow(330, 326, 376, 326)).attr('marker-end', 'url(#aa-a)');
    const wB2 = wB.append('path').attr('d', elbow(720, 326, 766, 326)).attr('marker-end', 'url(#aa-a)');
    const CAP = [
      [`A condition is declared over linked data: churn risk above ${AA.threshold} for any customer segment. Today Gold sits at ${AA.before}.`, `${AA.metric} <b>${AA.before}</b> · below ${AA.threshold}`],
      ['The value crosses the threshold, so the action fires. Its effects are declared too, so the reason stays in the graph.', `<b>${AA.after}</b> > ${AA.threshold} · ${AA.effects.length} effects run`],
      ['An agent wants to act on it. The authority relation says who decides retention offers, and how far, backed by evidence.', `DNA coefficient <b>${AA.dna}</b> ≤ ${AA.dnaMax} · affirmed ${AA.affirmed[0]} of ${AA.affirmed[1]}`],
      ['The gate is deterministic: the agent may go up to its limit, and anything beyond goes to the people who own the decision.', `allowed <b>${AA.limit}%</b> · escalated ${AA.ask - AA.limit} points`],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state, v = s >= 1 ? AA.after : AA.before, hot = v > AA.threshold, dim = 0.18;
      setButtons(s);
      T(dot, animate).attr('cx', gx(v)).attr('fill', hot ? COL.bad : COL.ok);
      T(dotV, animate).attr('x', gx(v));
      dotV.text(v).attr('fill', hot ? COL.bad : COL.ok);
      T(cond, animate, DUR.fade).attr('opacity', 1);
      [act, ...effs, wA1, ...wA2].forEach(x => T(x, animate, DUR.fade).attr('opacity', s >= 1 ? 1 : dim));
      [agent, ar, wB1].forEach(x => T(x, animate, DUR.fade).attr('opacity', s >= 2 ? 1 : dim));
      [dec, wB2].forEach(x => T(x, animate, DUR.fade).attr('opacity', s >= 3 ? 1 : dim));
      setCap(slide, 'actions-authority', CAP[s]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });

  /* ───────── 11 · policies: assets resolved by meaning → one policy → compiled per platform ───────── */
  registerViz('policies', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-policies'), W, H);
    arrowMarker(svg, 'po-a', COL.muted);
    header(svg, 20, 22, 'Assets, resolved by meaning'); header(svg, 420, 22, 'One access policy · W3C ODRL'); header(svg, 870, 22, 'Compiled per platform');
    const AY = i => 40 + i * 60, TY = i => 40 + i * 70;
    const assets = svg.append('g').selectAll('g').data(PO.assets).join('g').attr('transform', (_, i) => `translate(20,${AY(i)})`);
    const abox = assets.append('rect').attr('width', 310).attr('height', 48).attr('rx', 9).attr('fill', COL.grid).attr('stroke-width', 1.4);
    assets.append('text').attr('class', 'mono').attr('x', 12).attr('y', 20).attr('font-size', 12.5).attr('fill', COL.ink).text(a => a[0]);
    assets.append('text').attr('x', 298).attr('y', 20).attr('text-anchor', 'end').attr('font-size', 11).attr('font-weight', 600).attr('fill', COL.muted).text(a => a[1]);
    const abadge = assets.append('text').attr('x', 12).attr('y', 38).attr('font-size', 11).attr('fill', COL.cat[3]).text('◆ Personal data · inherited');
    const pol = svg.append('g').attr('transform', 'translate(420,70)');
    pol.append('rect').attr('width', 360).attr('height', 210).attr('rx', 12).attr('fill', d3.color(COL.accent).copy({ opacity: 0.16 })).attr('stroke', COL.accent).attr('stroke-width', 1.6);
    pol.append('text').attr('x', 16).attr('y', 30).attr('font-size', 14).attr('font-weight', 700).attr('fill', COL.ink).text('Personal data, masked for analysts');
    PO.rule.forEach(([k, v], i) => { pol.append('text').attr('class', 'mono').attr('x', 16).attr('y', 70 + i * 32).attr('font-size', 12).attr('fill', COL.muted).text(k);
      pol.append('text').attr('class', 'mono').attr('x', 112).attr('y', 70 + i * 32).attr('font-size', 12).attr('fill', COL.ink).text(v); });
    claim(PO.rule.every(([, v]) => 112 + textW(v, 12, { mono: true }) < 350), 'policies: every rule line fits the policy card');
    const tg = svg.append('g').selectAll('g').data(PO.targets).join('g').attr('transform', (_, i) => `translate(870,${TY(i)})`);
    tg.append('rect').attr('width', 310).attr('height', 58).attr('rx', 9).attr('fill', COL.grid).attr('stroke', COL.cat[0]).attr('stroke-width', 1.4);
    tg.append('text').attr('x', 12).attr('y', 22).attr('font-size', 13).attr('font-weight', 700).attr('fill', COL.ink).text(t => t[0]);
    const tart = tg.append('text').attr('class', 'mono').attr('x', 12).attr('y', 44).attr('font-size', 11.5).attr('fill', COL.muted).text(t => t[1]);
    const tmode = tg.append('text').attr('x', 298).attr('y', 22).attr('text-anchor', 'end').attr('font-size', 11).attr('font-weight', 700).attr('fill', COL.ok).text(t => t[2]);
    const wl = svg.append('g').attr('fill', 'none').attr('stroke', COL.cat[3]).attr('stroke-width', 1.5).selectAll('path').data(PO.assets).join('path')
      .attr('d', (_, i) => elbow(330, AY(i) + 24, 416, 175, 372)).attr('marker-end', 'url(#po-a)');
    const wr = svg.append('g').attr('fill', 'none').attr('stroke', COL.cat[0]).attr('stroke-width', 1.5).selectAll('path').data(PO.targets).join('path')
      .attr('d', (_, i) => elbow(780, 175, 866, TY(i) + 29, 824)).attr('marker-end', 'url(#po-a)');
    const audit = svg.append('g').attr('transform', 'translate(420,300)');
    audit.append('rect').attr('width', 360).attr('height', 56).attr('rx', 10).attr('fill', COL.grid).attr('stroke', COL.ok);
    audit.append('text').attr('x', 14).attr('y', 23).attr('font-size', 13).attr('font-weight', 700).attr('fill', COL.ink).text('Grant ledger, in one place');
    audit.append('text').attr('x', 14).attr('y', 42).attr('font-size', 11.5).attr('fill', COL.muted).text('Who has what, since when, until when, on what basis');
    const mk = svg.append('g').attr('transform', 'translate(420,368)');
    mk.append('rect').attr('width', 760).attr('height', 50).attr('rx', 10).attr('fill', 'none').attr('stroke', COL.muted).attr('stroke-dasharray', '5 4');
    mk.append('text').attr('x', 14).attr('y', 21).attr('font-size', 13).attr('font-weight', 700).attr('fill', COL.ink).text('Open marketplaces: offerings described by meaning');
    mk.append('text').attr('x', 14).attr('y', 39).attr('font-size', 11.5).attr('fill', COL.muted).text('Published as DPROD and DCAT-AP, with concepts and ODRL offer terms, to peer catalogs and data spaces');
    statusChip(mk, 746, 22, 'exploring', { anchor: 'end' });
    statusChip(svg.append('g'), 780, 52, 'progress', { anchor: 'end' });
    const plats = new Set(PO.assets.map(a => a[1]));
    const CAP = [
      ['The policy is written once, in W3C ODRL: analysts may read personal data, with email and phone masked.', `<b>1</b> policy · ${PO.rule.length} parts`],
      ['Its target is a concept, not a list of tables: every asset linked to Personal data, directly or by inheritance.', `<b>${PO.assets.length}</b> assets resolved · ${plats.size} platforms`],
      ['Ontos compiles the policy into each platform\'s own constructs: grants and masks, roles, files or scripts.', `<b>${PO.targets.length}</b> targets · 1 source policy`],
      ['Delivery follows each target\'s mode, and every effective grant lands in one ledger that security can audit.', `${list([...new Set(PO.targets.map(t => t[2]))])} delivery · <b>1</b> ledger`],
      ['The same meaning lets products be offered beyond the workspace, to marketplaces that understand the terms.', 'access policies <b>in progress</b> · marketplaces exploring'],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state, dim = 0.16;
      setButtons(s);
      T(assets, animate, DUR.fade).attr('opacity', s >= 1 ? 1 : dim);
      abox.attr('stroke', s >= 1 ? COL.cat[3] : COL.faint);
      T(abadge, animate, DUR.fade).attr('opacity', s >= 1 ? 1 : 0);
      T(wl, animate, DUR.fade).attr('opacity', s >= 1 ? 1 : 0);
      T(tg, animate, DUR.fade).attr('opacity', s >= 2 ? 1 : dim);
      T(wr, animate, DUR.fade).attr('opacity', s >= 2 ? 1 : 0);
      T(tmode, animate, DUR.fade).attr('opacity', s >= 3 ? 1 : 0);
      T(audit, animate, DUR.fade).attr('opacity', s >= 3 ? 1 : dim);
      T(mk, animate, DUR.fade).attr('opacity', s >= 4 ? 1 : dim);
      setCap(slide, 'policies', CAP[s]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });

  /* ───────── 12 · pipelines: three joins judged by name, then by meaning ───────── */
  registerViz('pipelines', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-pipelines'), W, H);
    const RY = i => 50 + i * 100, SX = 620, SW = 150;
    [['Join', 20], ['Name similarity', SX], ['Ontology properties', 810], ['Verdict', 1000]].forEach(([t, x]) => header(svg, x, 26, t));
    const rows = svg.append('g').selectAll('g').data(PL.joins).join('g').attr('transform', (_, i) => `translate(0,${RY(i)})`);
    rows.append('rect').attr('x', 10).attr('width', W - 20).attr('height', 84).attr('rx', 10).attr('fill', COL.grid);
    rows.append('text').attr('class', 'mono').attr('x', 24).attr('y', 30).attr('font-size', 12.5).attr('fill', COL.ink).text(j => j[0]);
    rows.append('text').attr('class', 'mono').attr('x', 24).attr('y', 56).attr('font-size', 12.5).attr('fill', COL.ink).text(j => `⋈ ${j[1]}`);
    claim(PL.joins.every(j => 24 + textW(`⋈ ${j[1]}`, 12.5, { mono: true }) < SX - 20), 'pipelines: join names fit before the similarity column');
    rows.append('rect').attr('x', SX).attr('y', 30).attr('width', SW).attr('height', 14).attr('rx', 4).attr('fill', COL.faint);
    rows.append('rect').attr('x', SX).attr('y', 30).attr('height', 14).attr('rx', 4).attr('width', j => j.sim * SW).attr('fill', COL.cat[0]);
    rows.append('text').attr('class', 'mono').attr('x', SX + SW + 8).attr('y', 42).attr('font-size', 11.5).attr('fill', COL.ink).text(j => j.sim.toFixed(2));
    const naive = rows.append('text').attr('x', SX).attr('y', 66).attr('font-size', 11).attr('fill', COL.muted).text(j => (j.sim >= 0.5 ? 'names look alike' : 'names look unrelated'));
    const props = rows.append('g').attr('transform', 'translate(810,0)');
    props.append('text').attr('class', 'mono').attr('y', 30).attr('font-size', 11.5).attr('fill', COL.cat[2]).text(j => `● ${j[2]}`);
    props.append('text').attr('class', 'mono').attr('y', 56).attr('font-size', 11.5).attr('fill', COL.cat[2]).text(j => `● ${j[3]}`);
    const VC = () => ({ ok: COL.ok, bad: COL.bad, warn: COL.hot }), VS = { ok: '✓', bad: '✗', warn: '!' };
    const verdict = rows.append('g').attr('transform', 'translate(1000,0)');
    verdict.append('text').attr('y', 34).attr('font-size', 20).attr('font-weight', 700).attr('fill', j => VC()[j[4]]).text(j => VS[j[4]]);
    verdict.each(function (j) { fillText(d3.select(this).append('text').attr('x', 24).attr('y', 30).attr('fill', COL.ink), j[5], { size: 12, minSize: 10, maxW: 160, maxLines: 3 }); });
    const when = svg.append('g').attr('transform', 'translate(10,358)');
    [['Before', 'checked while the pipeline is designed, in the notebook or by an agent'], ['After', 'checked on the lineage of pipelines already running']]
      .forEach(([k, v], i) => { const g = when.append('g').attr('transform', `translate(${i * 595},0)`);
        g.append('rect').attr('width', 585).attr('height', 56).attr('rx', 10).attr('fill', d3.color(COL.accent).copy({ opacity: 0.14 })).attr('stroke', COL.accent);
        g.append('text').attr('x', 14).attr('y', 23).attr('font-size', 13).attr('font-weight', 700).attr('fill', COL.ink).text(k);
        g.append('text').attr('x', 14).attr('y', 42).attr('font-size', 11.5).attr('fill', COL.muted).text(v); });
    const n = k => PL.joins.filter(j => j[4] === k).length;
    const CAP = [
      ['By name alone, store_key and store_id look like a match, while cid and cust_id look unrelated.', `similarity <b>${PL.joins[1].sim.toFixed(2)}</b> vs ${PL.joins[0].sim.toFixed(2)} · Levenshtein on column names`],
      ['Semantic links say what each column means: the property behind it, from the ontology.', `<b>${PL.joins.length * 2}</b> columns · ${new Set(PL.joins.flatMap(j => [j[2], j[3]])).size} distinct properties`],
      ['Same property means a meaningful join; different properties mean a wrong one, however alike the names look.', `<b>${n('ok')}</b> meaningful · ${n('bad')} wrong · ${n('warn')} needs an agreement`],
      ['The same check runs before a pipeline is built and after, against the lineage of pipelines already running.', 'pipeline validation · <b>exploring</b>'],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state;
      setButtons(s);
      T(naive, animate, DUR.fade).attr('opacity', s === 0 ? 1 : 0.35);
      T(props, animate, DUR.fade).attr('opacity', s >= 1 ? 1 : 0);
      T(verdict, animate, DUR.fade).attr('opacity', s >= 2 ? 1 : 0);
      T(when, animate, DUR.fade).attr('opacity', s >= 3 ? 1 : 0.12);
      setCap(slide, 'pipelines', CAP[s]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });

  /* ───────── 13 · agents: one task, six stages, a token moving stage by stage ───────── */
  registerViz('agents', slide => {
    const W = 1200, H = 430, svg = svgIn(slide.querySelector('#stage-agents'), W, H);
    const CX = i => 110 + i * 196, CW = 180, TY = 352;
    const cols = svg.append('g').selectAll('g').data(AG.stages).join('g').attr('transform', (_, i) => `translate(${CX(i) - CW / 2},0)`);
    cols.append('text').attr('x', 0).attr('y', 30).attr('font-size', 14).attr('font-weight', 700).attr('fill', COL.ink).text(s => s[0]);
    cols.each(function (s) { statusChip(d3.select(this), CW, 26, s[4], { anchor: 'end' }); });
    cols.append('rect').attr('y', 50).attr('width', CW).attr('height', 104).attr('rx', 10).attr('fill', COL.grid).attr('stroke', COL.cat[4]);
    cols.append('text').attr('x', 10).attr('y', 70).attr('font-size', 10.5).attr('font-weight', 700).attr('letter-spacing', '.1em').attr('fill', COL.muted).text('AGENT ASKS');
    cols.each(function (s) {
      const g = d3.select(this);
      // Tool names are one unbreakable word: shrink to the card width instead of wrapping.
      const mono = s[1].includes('_'), fs = Math.min(11.5, 11.5 * (CW - 20) / textW(s[1], 11.5, { mono }));
      g.append('text').attr('class', mono ? 'mono' : null).attr('x', 10).attr('y', 92).attr('font-size', fs).attr('fill', COL.ink).text(s[1]);
      claim(fs >= 9, `agents: tool name ${s[1]} stays readable`);
      g.append('text').attr('class', 'mono').attr('x', 10).attr('y', 140).attr('font-size', 11).attr('fill', COL.muted).text(s[2]);
    });
    const ans = cols.append('g').attr('transform', 'translate(0,172)');
    ans.append('rect').attr('width', CW).attr('height', 120).attr('rx', 10).attr('fill', d3.color(COL.accent).copy({ opacity: 0.16 })).attr('stroke', COL.accent);
    ans.append('text').attr('x', 10).attr('y', 20).attr('font-size', 10.5).attr('font-weight', 700).attr('letter-spacing', '.1em').attr('fill', COL.muted).text('ONTOS ANSWERS');
    ans.each(function (s) { fillText(d3.select(this).append('text').attr('x', 10).attr('y', 42).attr('fill', COL.ink), s[3], { size: 12.5, minSize: 10.5, maxW: CW - 20, maxLines: 4 }); });
    svg.append('line').attr('x1', CX(0)).attr('x2', CX(AG.stages.length - 1)).attr('y1', TY).attr('y2', TY).attr('stroke', COL.faint).attr('stroke-width', 3);
    const marks = svg.append('g').selectAll('circle').data(AG.stages).join('circle').attr('cx', (_, i) => CX(i)).attr('cy', TY).attr('r', 6).attr('stroke', COL.stage).attr('stroke-width', 2);
    const token = svg.append('circle').attr('cy', TY).attr('r', 11).attr('fill', COL.hot).attr('stroke', COL.stage).attr('stroke-width', 3);
    svg.append('text').attr('x', W / 2).attr('y', 400).attr('text-anchor', 'middle').attr('font-size', 13).attr('fill', COL.muted).text(AG.task);
    const tally = k => AG.stages.filter(x => x[4] === k).length;
    const CAP = [
      ['The agent first asks what churn means, then which products carry that concept, with their owners.', `stages <b>1–2</b> · ${AG.stages.slice(0, 2).map(x => x[1]).join(', ')}`],
      ['Before it touches data, it checks its access, then resolves how far it may go on an offer.', `stages <b>3–4</b> · access policies and authority in progress`],
      ['It validates its own join, then delivers a draft product that goes through review like any other.', `stages <b>5–6</b> · ${tally('today')} of ${AG.stages.length} calls available today`],
    ];
    let state = 0;
    const setButtons = bindButtons(slide, '.state-btn', v => { state = Number(v); paint(true); });
    function paint(animate) {
      const s = state, on = new Set(AG.groups.slice(0, s + 1).flat()), now = new Set(AG.groups[s]);
      setButtons(s);
      T(cols, animate, DUR.fade).attr('opacity', (_, i) => (on.has(i) ? 1 : 0.2));
      T(ans, animate, DUR.fade).attr('opacity', (_, i) => (on.has(i) ? 1 : 0));
      T(marks, animate, DUR.fade).attr('fill', (_, i) => (now.has(i) ? COL.hot : on.has(i) ? COL.muted : COL.faint));
      T(token, animate).attr('cx', CX(Math.max(...AG.groups[s])));
      setCap(slide, 'agents', CAP[s]);
    }
    paint(false);
    return { enter: () => paint(false), teardown: () => svg.selectAll('*').interrupt() };
  });
  </script>
